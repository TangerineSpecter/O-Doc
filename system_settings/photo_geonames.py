"""GeoNames 在线查询。只在进程内短暂缓存结果，不将照片坐标写入模型。"""
from hashlib import sha256
from math import isfinite
from threading import Lock
from time import time

import requests
from django.core.cache.backends.locmem import LocMemCache
from rest_framework import serializers

from .models import SystemSetting

KEY = 'photo_geonames'
_cache = LocMemCache(KEY, {'MAX_ENTRIES': 1024})
_locks = [Lock() for _ in range(32)]
_quota_lock = Lock()


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status


class Config(serializers.Serializer):
    username = serializers.RegexField(r'^[a-zA-Z0-9_.-]+$', max_length=100, allow_blank=True)
    enabled = serializers.BooleanField()
    auto_gps = serializers.BooleanField()

    def validate(self, attrs):
        if attrs['enabled'] and not attrs['username']:
            raise serializers.ValidationError('请填写 GeoNames 用户名')
        return attrs


def config() -> dict:
    return SystemSetting.objects.filter(pk=KEY).values_list('value', flat=True).first() or {
        'username': '', 'enabled': False, 'auto_gps': False,
    }


class Query(serializers.Serializer):
    query = serializers.CharField(max_length=120, required=False)
    latitude = serializers.FloatField(min_value=-90, max_value=90, required=False)
    longitude = serializers.FloatField(min_value=-180, max_value=180, required=False)
    automatic = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if 'query' in attrs:
            if 'latitude' not in attrs and 'longitude' not in attrs and not attrs['automatic']:
                return attrs
        elif all(k in attrs and isfinite(attrs[k]) for k in ('latitude', 'longitude')):
            return attrs
        raise serializers.ValidationError('请输入城市名称或有效坐标')


class Candidate(serializers.Serializer):
    geoname_id = serializers.IntegerField(min_value=1, max_value=9007199254740991)
    country_code = serializers.RegexField('^[A-Z]{2}$')
    country = serializers.CharField(max_length=100)
    geoname_name = serializers.CharField(max_length=200)
    original_name = serializers.CharField(max_length=300, allow_blank=True)
    admin_name = serializers.CharField(max_length=300, allow_blank=True)
    latitude = serializers.DecimalField(9, 6, min_value=-90, max_value=90)
    longitude = serializers.DecimalField(9, 6, min_value=-180, max_value=180)


def _project(row: dict) -> dict:
    item = Candidate(data={
        'geoname_id': row['geonameId'], 'country_code': row['countryCode'],
        'country': row['countryName'], 'geoname_name': row['name'],
        'admin_name': row.get('adminName1', ''), 'original_name': row.get('toponymName', ''),
        'latitude': f"{float(row['lat']):.6f}", 'longitude': f"{float(row['lng']):.6f}",
    })
    if not item.is_valid():
        raise ValueError
    return dict(item.data)


def lookup(username: str, *, query: str = '', latitude: float = 0, longitude: float = 0,
           probe: bool = False, automatic: bool = False) -> list[dict]:
    if query:
        method = 'searchJSON'
        params = {'q': query, 'featureClass': 'P', 'maxRows': 8}
    else:
        method = 'findNearbyPlaceNameJSON'
        params = {'lat': round(latitude, 4), 'lng': round(longitude, 4), 'cities': 'cities15000',
                  'localCountry': 'true', 'maxRows': 1}
    params.update(lang='zh', username=username)
    key = sha256(str(params).encode()).hexdigest()
    with _locks[int(key[:2], 16) % len(_locks)]:
        cached = _cache.get(key)
        if not probe and cached is not None:
            return cached
        with _quota_lock:
            minute = f'limit-{int(time() // 60)}'
            count = _cache.get(minute, 0)
            if count >= 60:
                raise ServiceError('地点查询频繁，请稍后重试', 429)
            _cache.set(minute, count + 1, 65)
        try:
            response = requests.get(f'https://secure.geonames.org/{method}', params=params,
                                    timeout=(3, 6), allow_redirects=False)
            response.raise_for_status()
            data = response.json()
            if 'status' in data:
                if data['status'].get('value') in (18, 19, 20):
                    raise ServiceError('GeoNames 查询额度已用完，请稍后重试', 429)
                raise ServiceError('GeoNames 拒绝查询，请检查用户名和免费服务启用状态', 400)
            if not isinstance(data['geonames'], list):
                raise ValueError
            results = [_project(row) for row in data['geonames']]
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            raise ServiceError('GeoNames 暂不可用，请选择已有城市或手动添加') from None
        _cache.set(key, results, 900)
        return results

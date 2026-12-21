from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError, NotFound

from .models import GeoBinding, GeoLocation
from .photo_countries import country_code, same_country
from .sync_state import record_bulk_change


def locked(pk: str) -> GeoLocation:
    try:
        return GeoLocation.objects.select_for_update().get(pk=pk)
    except GeoLocation.DoesNotExist:
        raise NotFound('地点已不存在') from None


def detach_deleted(city: GeoLocation) -> None:
    photos = city.images.filter(is_valid=False)
    record_bulk_change(photos)
    photos.update(location=None, updated_at=timezone.now())


def validate_country(city: GeoLocation, name: str, code: str) -> None:
    if (country_code(name) not in ('', code) or city.bindings.exclude(country_code=code).exists()
            or not (same_country(city.country, name) or country_code(city.country) == code)):
        raise ValidationError('国家与 GeoNames 地点不一致，请核对国家或候选城市')


def refresh_photos(source: GeoLocation, target: GeoLocation) -> None:
    values = dict(country=target.country, city=target.city, latitude=target.latitude, longitude=target.longitude)
    photos = source.images.all()
    if source.pk == target.pk:
        photos = photos.exclude(**values)
    # 锁住本批照片，避免同步修订记录和实际迁移的照片集合不一致。
    cursor = None
    while True:
        page = photos.filter(pk__gt=cursor) if cursor is not None else photos
        ids = list(page.select_for_update().order_by('pk').values_list('pk', flat=True)[:500])
        if not ids:
            break
        batch = photos.filter(pk__in=ids)
        record_bulk_change(batch)
        batch.update(location=target, **values, updated_at=timezone.now())
        cursor = ids[-1]


@transaction.atomic
def bind(candidate: dict, target_id: str = '', city: str = '') -> GeoLocation:
    target = locked(target_id) if target_id else None
    gid = candidate['geoname_id']
    current = GeoBinding.objects.filter(pk=gid).select_related('location').first()
    if current:
        if target and target.pk != current.location_id:
            raise ValidationError('该 ID 已绑定其他城市，请先核对或归并')
        return current.location
    if not target:
        # 同一城市在不同设备首次在线录入时使用相同主键，手动旧地点仍保留原 ID。
        identity = f'loc_geo_{gid}'
        # 解除绑定后旧地点可能仍占用该主键，不可覆盖或推断其当前身份。
        identity_fields = {} if GeoLocation.objects.filter(pk=identity).exists() else {'id': identity}
        target = GeoLocation.objects.create(
            **identity_fields, country=candidate['country'], city=city or candidate['geoname_name'][:100],
            latitude=candidate['latitude'], longitude=candidate['longitude'])
    validate_country(target, candidate['country'], candidate['country_code'])
    GeoBinding.objects.create(location=target, **{
        key: candidate[key] for key in ('geoname_id', 'country_code', 'geoname_name', 'original_name', 'admin_name')
    })
    return target


@transaction.atomic
def merge(source_id: str, target_id: str) -> GeoLocation:
    if source_id == target_id:
        raise ValidationError('请选择另一个目标城市')
    cities = {pk: locked(pk) for pk in sorted([source_id, target_id])}
    source, target = cities[source_id], cities[target_id]
    codes = set(GeoBinding.objects.filter(location__in=[source, target]).values_list('country_code', flat=True))
    if len(codes) > 1 or not same_country(source.country, target.country):
        raise ValidationError('只能归并同一国家的城市')
    refresh_photos(source, target)
    bindings = source.bindings.all()
    record_bulk_change(bindings)
    bindings.update(location=target)
    source.delete()
    return target

"""同步时间编码：沿用 Django 毫秒精度，省略全零小数，不改写业务字符串。"""
import datetime
import re

from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder

_PRIMITIVE_TYPES = (str, int, float, bool, type(None))


def normalize_datetime_fraction(value: str) -> str:
    """仅供已识别的日期列使用，保留有效小数及原有时区。"""
    return re.sub(r'(?<=\d{2}:\d{2}:\d{2})\.0+(?=Z?$|[+-]\d{2}:\d{2}$)', '', value)


class SyncJSONEncoder(DjangoJSONEncoder):
    def default(self, value):
        encoded = super().default(value)
        if isinstance(value, (datetime.datetime, datetime.time)):
            return normalize_datetime_fraction(encoded)
        return encoded


_DEFAULT_ENCODER = SyncJSONEncoder()


def normalize_serialized_value(value, _encoder: SyncJSONEncoder | None = None):
    """将 Python 序列化器产出归一为与 SyncJSONEncoder JSON 解码等价的轻量结构。"""
    encoder = _encoder or _DEFAULT_ENCODER
    if type(value) in _PRIMITIVE_TYPES:
        return value
    if isinstance(value, dict):
        return {
            (key if type(key) is str else str(key)): normalize_serialized_value(item, encoder)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [normalize_serialized_value(item, encoder) for item in value]
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    return encoder.default(value)


def serialize_queryset(queryset, *, chunk_size: int = 2000) -> list[dict]:
    """流式导出 QuerySet，避免先编码巨型 JSON 字符串再立即 json.loads。"""
    encoder = SyncJSONEncoder()
    rows = serializers.serialize('python', queryset.iterator(chunk_size=chunk_size))
    return [
        {
            'model': row['model'],
            'pk': normalize_serialized_value(row['pk'], encoder),
            'fields': normalize_serialized_value(row['fields'], encoder),
        }
        for row in rows
    ]

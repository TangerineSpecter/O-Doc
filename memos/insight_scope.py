from contextlib import closing
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q
from rest_framework import serializers

from .insight_analysis import MAX_NOTES, partition
from .models import Memo


class InsightScope(serializers.Serializer):
    start_date = serializers.DateField(required=False, allow_null=True)
    end_date = serializers.DateField(required=False, allow_null=True)
    tags = serializers.ListField(child=serializers.CharField(max_length=120), max_length=50, required=False)
    time_zone = serializers.CharField(max_length=100, default='UTC')

    def validate(self, attrs):
        try:
            ZoneInfo(attrs['time_zone'])
        except (KeyError, ValueError) as exc:
            raise serializers.ValidationError('时区无效') from exc
        start, end = attrs.get('start_date'), attrs.get('end_date')
        if any(day and not date(1900, 1, 1) <= day <= date(9998, 12, 31) for day in (start, end)):
            raise serializers.ValidationError('日期超出支持范围')
        if start and end and start > end:
            raise serializers.ValidationError('结束日期不能早于开始日期')
        attrs['tags'] = sorted(set(attrs.get('tags', [])))
        return attrs


def memo_scope(owner: str, scope: dict):
    rows = Memo.objects.filter(user_id=owner, is_valid=True)
    zone = ZoneInfo(scope['time_zone'])
    start, end = scope.get('start_date'), scope.get('end_date')
    if start:
        rows = rows.filter(created_at__gte=datetime.combine(start, time.min, zone))
    if end:
        rows = rows.filter(created_at__lt=datetime.combine(end + timedelta(days=1), time.min, zone))
    tags = Q()
    for tag in scope['tags']:
        tags |= Q(tag=tag) | Q(tag__startswith=f'{tag}/')
    return rows.filter(tags).order_by('created_at', 'pk')



def scope_batches(rows) -> list:
    material = rows.values_list('pk', 'content', 'tag', 'created_at')[:MAX_NOTES + 1]
    with closing(material.iterator(chunk_size=32)) as notes:
        return partition(
            {'id': pk, 'content': content, 'tag': tag, 'created_at': created.isoformat()}
            for pk, content, tag, created in notes
        )

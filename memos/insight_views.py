from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers

from learning.locking import course_lock
from system_settings.sync_state import permanent_deletion
from utils.drf_utils import get_current_user_identifier
from utils.response_utils import success_result, valid_result

from .insight_analysis import SCHEMES, InsightBudgetExceeded
from .insight_scope import InsightScope, memo_scope, scope_batches
from .insight_services import create_insight
from .insight_worker import start_worker
from .models import MemoInsight, MemoInsightJob
from .sprout_views import SproutAPIView


class InsightInput(serializers.Serializer):
    scope = InsightScope()
    scheme = serializers.ChoiceField(choices=SCHEMES)
    request_key = serializers.RegexField(r'^[0-9a-f]{32}\Z', max_length=32)


def _summary(row: MemoInsight | MemoInsightJob) -> dict:
    return {
        'id': row.pk, 'scheme': row.scheme, 'scope': row.scope,
        'note_count': row.note_count, 'created_at': row.created_at,
        'title': row.result['title'] if isinstance(row, MemoInsight) else '',
    }


def _detail(row: MemoInsight | MemoInsightJob) -> dict:
    data = _summary(row)
    if isinstance(row, MemoInsightJob):
        return {**data, 'status': row.status, 'processed_count': row.processed_count, 'error': row.error}
    source_ids = {key for item in row.result['findings'] for key in item['source_ids']}
    available = memo_scope(row.owner_id, {'tags': [], 'time_zone': 'UTC'}).filter(pk__in=source_ids)
    return {
        **data, 'status': 'ready', 'processed_count': row.note_count, 'result': row.result,
        'available_source_ids': list(available.values_list('pk', flat=True)),
    }


class InsightPreviewView(SproutAPIView):
    def post(self, request):
        scope = InsightScope(data=request.data)
        if not scope.is_valid():
            return valid_result(msg='时间或标签范围无效', status=400)
        rows = memo_scope(get_current_user_identifier(request), scope.validated_data)
        try:
            batches = scope_batches(rows)
        except InsightBudgetExceeded:
            return success_result(data={'note_count': rows.count(), 'over_budget': True})
        return success_result(data={'note_count': sum(map(len, batches)), 'over_budget': False})


class InsightListView(SproutAPIView):
    def get(self, request):
        owner = get_current_user_identifier(request)
        rows = MemoInsight.objects.filter(owner_id=owner).order_by('-created_at', '-pk')
        job = MemoInsightJob.objects.filter(owner_id=owner).order_by('-created_at', '-pk').first()
        reports = list(rows[:100])
        if job is not None and job.status == 'failed' and reports and reports[0].created_at >= job.created_at:
            job = None
        return success_result(data={'reports': [_summary(row) for row in reports],
                                    'active_job': _detail(job) if job is not None else None})

    def post(self, request):
        payload = InsightInput(data=request.data)
        if not payload.is_valid():
            return valid_result(msg='洞察方案或范围无效', status=400)
        owner = get_current_user_identifier(request)
        try:
            row = create_insight(owner, payload.validated_data['scope'], payload.validated_data['scheme'],
                                 payload.validated_data['request_key'])
        except serializers.ValidationError as exc:
            return valid_result(msg=str(exc.detail[0]), status=400)
        start_worker()
        return success_result(data=_detail(row))


class InsightDetailView(SproutAPIView):
    def get(self, request, insight_id):
        owner = get_current_user_identifier(request)
        job = MemoInsightJob.objects.filter(pk=insight_id, owner_id=owner).first()
        row = job if job is not None else get_object_or_404(MemoInsight, pk=insight_id, owner_id=owner)
        return success_result(data=_detail(row))

    def delete(self, request, insight_id):
        owner = get_current_user_identifier(request)
        with course_lock(f'memo-insight:{owner}'), transaction.atomic(), permanent_deletion():
            row = get_object_or_404(MemoInsight.objects.select_for_update(), pk=insight_id, owner_id=owner)
            row.delete()
        return success_result()

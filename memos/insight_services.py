from hashlib import sha256

from django.db import transaction
from rest_framework import serializers

from learning.locking import course_lock
from system_settings.models import AIModel, SyncEntityState, SystemSetting
from utils.ai_service import AIService

from .insight_scope import InsightScope, memo_scope, scope_batches
from .models import MemoInsight, MemoInsightJob


def create_insight(owner: str, scope: dict, scheme: str, key: str) -> MemoInsight | MemoInsightJob:
    job_id = sha256(f'{owner}:{key}'.encode()).hexdigest()[:32]
    with course_lock(f'memo-insight:{owner}'), transaction.atomic():
        existing_job = MemoInsightJob.objects.filter(pk=job_id, owner_id=owner).first()
        if existing_job is not None:
            return existing_job
        existing = MemoInsight.objects.filter(pk=job_id, owner_id=owner).first()
        if existing is not None:
            return existing
        if MemoInsightJob.objects.filter(owner_id=owner, status__in=('pending', 'running')).exists():
            raise serializers.ValidationError('已有洞察正在生成，请先查看当前任务')
        if SyncEntityState.objects.filter(model_label='memos.memoinsight', object_pk=job_id, is_deleted=True).exists():
            raise serializers.ValidationError('这份洞察已删除，请重新选择方案')
        try:
            batches = scope_batches(memo_scope(owner, scope))
            if not batches:
                raise ValueError('当前范围没有可分析的闪念')
            config = AIService.get_default_client_config()
            if config.get('model_type') != 'chat':
                raise ValueError('请先配置系统默认对话模型')
        except (AIModel.DoesNotExist, SystemSetting.DoesNotExist) as exc:
            raise serializers.ValidationError('请先配置系统默认对话模型') from exc
        except ValueError as exc:
            message = '请先配置系统默认对话模型' if str(exc) == 'No default model configured' else str(exc)
            raise serializers.ValidationError(message) from exc
        return MemoInsightJob.objects.create(
            id=job_id, owner_id=owner, scope=dict(InsightScope(scope).data), scheme=scheme,
            model_id=config['model_id'], note_count=sum(map(len, batches)), materials=batches,
        )

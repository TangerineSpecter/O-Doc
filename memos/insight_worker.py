import logging
import os
import sys
import threading
import time
from datetime import timedelta

from django.db import close_old_connections, transaction
from django.utils import timezone

from learning.locking import course_lock, domain_lock
from utils.ai_observer import observe_ai
from utils.ai_service import AIService
from utils.bounded_completion import complete
from utils.token_usage import usage_scope

from .insight_analysis import MAX_RUN_SECONDS, OUTPUT_TOKENS, analyze
from .models import MemoInsight, MemoInsightJob

logger = logging.getLogger(__name__)
_started = False
_lock = threading.Lock()
_wake = threading.Event()


class JobInterrupted(Exception):
    pass


def tick() -> bool:
    now = timezone.now()
    with domain_lock(), transaction.atomic():
        MemoInsightJob.objects.filter(status='running', expires_at__lte=now).update(
            status='failed', materials=[], error='生成中断或超时，可以重新执行',
        )
        job = MemoInsightJob.objects.select_for_update().filter(status='pending').order_by('created_at').first()
        if job is None:
            return False
        job.status = 'running'
        job.expires_at = now + timedelta(seconds=MAX_RUN_SECONDS)
        job.save(update_fields=['status', 'expires_at'])

    deadline = time.monotonic() + MAX_RUN_SECONDS

    def active():
        return MemoInsightJob.objects.filter(pk=job.pk, status='running', expires_at__gt=timezone.now())

    def check():
        if time.monotonic() >= deadline or not active().exists():
            raise JobInterrupted()

    def progress(count):
        if not active().update(processed_count=count):
            raise JobInterrupted()

    def ask(prompt):
        check()
        return complete(config, prompt, json_output=True, max_tokens=OUTPUT_TOKENS, extra_body={},
                        deadline_seconds=min(80, deadline - time.monotonic()), allow_retries=False)

    try:
        config = AIService.get_client_config_for_model(job.model_id)
        with usage_scope(owner_id=job.owner_id, purpose='memo_insight', capture_content=False), observe_ai(lambda *args: None, check):
            result = analyze(job.scheme, job.materials, ask, progress)
        with course_lock(f'memo-insight:{job.owner_id}'), transaction.atomic():
            current = active().select_for_update().first()
            if current is not None:
                MemoInsight.objects.create(
                    id=job.pk, owner_id=job.owner_id, scheme=job.scheme, scope=job.scope,
                    model_id=job.model_id, note_count=job.note_count, result=result,
                )
                current.delete()
    except Exception as exc:
        message = '生成中断或超时，可以重新执行'
        if not isinstance(exc, (JobInterrupted, TimeoutError)):
            logger.warning('Memo insight failed: id=%s error_type=%s', job.pk, type(exc).__name__)
            message = '未能生成完整报告，请检查模型配置或缩小范围后重试'
        MemoInsightJob.objects.filter(pk=job.pk, status='running').update(status='failed', materials=[], error=message)
    return True


def reset_execution():
    MemoInsightJob.objects.filter(status__in=('pending', 'running')).update(
        status='failed', materials=[], error='同步恢复中断了任务，可以重新执行',
    )


def _loop():
    from django.apps import apps
    apps.ready_event.wait()
    while True:
        try:
            close_old_connections()
            if tick():
                continue
        except Exception as exc:
            logger.warning('Memo insight worker check failed: %s', type(exc).__name__)
        finally:
            close_old_connections()
        _wake.wait(3)
        _wake.clear()


def start_worker():
    global _started
    if os.environ.get('ODOC_ENABLE_MEMO_INSIGHT') == 'false' or any(
        arg in sys.argv for arg in ('test', 'migrate', 'makemigrations', 'check', 'collectstatic', 'shell')
    ):
        return
    with _lock:
        if not _started:
            _started = True
            threading.Thread(target=_loop, name='memo-insight', daemon=True).start()
    _wake.set()

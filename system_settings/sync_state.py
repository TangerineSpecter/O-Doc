"""v2 同步的本机修订状态与信号抑制开关。"""
import hashlib
import json
import threading
import uuid
from contextlib import contextmanager

from django.utils import timezone

DEVICE_SETTING_KEY = 'system_sync_v2_device'
# A normal SHA-256 hash is hexadecimal; this marker fits the existing 64-character field.
PERMANENT_DELETE_HASH_PREFIX = '!'
# 这些系统设置只属于当前这台设备，不进入快照，也不记入修订清单。
LOCAL_ONLY_SYSTEM_SETTING_KEYS = frozenset({
    'system_webdav_config',
    'system_webdav_sync_runtime',
    'system_embedding_recovery_runtime',
    'system_sync_v2_device',
    # Which local decision service is currently healthy. Another device must
    # not inherit a sticky backup for a service that is only down here.
    'system_decision_sticky',
})
LOCAL_ONLY_MODEL_LABELS = frozenset({
    'system_performance.performancepolicy', 'system_performance.performancebucket',
    'system_performance.performancesample', 'system_performance.performanceflushbatch',
    'system_performance.databasestatsnapshot', 'system_performance.performanceinflight',
    'memos.sproutjob',
    'memos.memoinsightjob',
    'memos.memocaptureauthorization',
    'system_settings.combatruntime', 'system_settings.fishingruntime', 'system_settings.tournamentruntime',
    'system_settings.agentmemorylease',
    'novel.job',
    'quant.job', 'quant.nativepythonjob', 'quant.aistudyjob', 'quant.connectorsecret',
    'quant.factorvector', 'quant.factorindexjob', 'quant.experimentjob', 'quant.validationjob', 'quant.researchcampaignjob', 'quant.intakebatchjob',
    'learning.runtime', 'learning.devicejob', 'learning.goaljob',
    'system_settings.investmentcache', 'system_settings.residentanalyticswork',
    'system_settings.marketruntime',
    'system_settings.markettick', 'system_settings.marketdispositiontask',
    'system_settings.travelruntime', 'system_settings.travelmaterialcache',
    'system_settings.travelseedstate',
    'system_settings.agentexecutionlease', 'system_settings.worldactionruntime',
    'system_settings.agentrandomruntime',
    'system_settings.agenttokenusage',
    'system_settings.syncentitystate', 'book_analysis.sourcecache',
    'book_analysis.segmentcache', 'book_analysis.analysisrun', 'book_analysis.workerlease',
    'book_analysis.executionevent',
    'article.videonotejob', 'article.imagevisualindex', 'article.imageindexjob', 'article.imageindexlease',
    'prompts.pendingarticleillustration',
    'prompts.agentpostillustration',
})
_local = threading.local()


def is_tracking_suspended():
    return bool(getattr(_local, 'suspended', False))


@contextmanager
def suspend_tracking():
    previous = is_tracking_suspended()
    _local.suspended = True
    try:
        yield
    finally:
        _local.suspended = previous


@contextmanager
def permanent_deletion():
    """Give explicit purge tombstones priority over concurrent edits, including cascades."""
    previous = bool(getattr(_local, 'permanent_deletion', False))
    _local.permanent_deletion = True
    try:
        yield
    finally:
        _local.permanent_deletion = previous


def get_device_id():
    from system_settings.models import SystemSetting
    setting, _ = SystemSetting.objects.get_or_create(
        key=DEVICE_SETTING_KEY,
        defaults={'value': {'device_id': uuid.uuid4().hex}, 'description': 'v2 同步设备标识'},
    )
    value = setting.value or {}
    device_id = value.get('device_id')
    if not device_id:
        device_id = uuid.uuid4().hex
        setting.value = {'device_id': device_id}
        setting.save(update_fields=['value'])
    return device_id


def canonical_hash(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def sync_entity_identity(model_label, object_pk, fields=None):
    """为跨设备独立创建的记录生成与序列化快照一致的业务身份。"""
    fields = fields or {}
    if model_label == 'auth.user' and fields.get('username'):
        return f"username:{fields['username']}"
    if model_label == 'auth.group' and fields.get('name'):
        return f"name:{fields['name']}"
    if model_label == 'user.userprofile' and fields.get('userid'):
        return f"userid:{fields['userid']}"
    if model_label == 'quant.researchdocument' and fields.get('entry'):
        return f"entry:{fields['entry']}"
    if model_label == 'system_settings.skill' and (fields.get('skill_key') or fields.get('source') == 'built_in'):
        return f"skill:{fields.get('skill_key') or fields.get('name', '')}"
    return str(object_pk)


def should_track(sender):
    return (
        sender._meta.app_label in {
            'article', 'anthology', 'categories', 'tags', 'assets', 'prompts', 'stats',
            'ai_assistant', 'system_settings', 'user', 'auth', 'book_analysis', 'whiteboard', 'memos', 'message', 'learning', 'novel', 'quant',
        }
        and sender._meta.label_lower not in LOCAL_ONLY_MODEL_LABELS
        and not sender._meta.auto_created
    )


def _is_device_local_setting(model_label, object_pk):
    return model_label == 'system_settings.systemsetting' and str(object_pk) in LOCAL_ONLY_SYSTEM_SETTING_KEYS


def record_change(sender, instance, deleted=False):
    if is_tracking_suspended() or not should_track(sender):
        return
    if _is_device_local_setting(sender._meta.label_lower, instance.pk):
        return
    from system_settings.models import SyncEntityState
    fields = {
        # Cascade deletion can remove a related row before this tombstone. Use
        # its stored FK value instead of dereferencing a now-missing object.
        field.name: getattr(instance, field.attname, None)
        for field in sender._meta.fields
    }
    state, _ = SyncEntityState.objects.update_or_create(
        model_label=sender._meta.label_lower,
        object_pk=sync_entity_identity(sender._meta.label_lower, instance.pk, fields),
        defaults={
            'revision_at': timezone.now(),
            'origin_device': get_device_id(),
            'is_deleted': deleted,
        },
    )
    if deleted and getattr(_local, 'permanent_deletion', False):
        previous_hash = state.content_hash.lstrip(PERMANENT_DELETE_HASH_PREFIX)
        state.content_hash = PERMANENT_DELETE_HASH_PREFIX + previous_hash[:63]
        state.save(update_fields=['content_hash', 'updated_at'])


def record_bulk_change(queryset):
    """QuerySet.update 不会触发 post_save，调用方须在批量写入前记录修订。"""
    if is_tracking_suspended() or not should_track(queryset.model):
        return
    object_pks = list(queryset.values_list(queryset.model._meta.pk.attname, flat=True))
    if queryset.model._meta.label_lower == 'system_settings.systemsetting':
        object_pks = [pk for pk in object_pks if not _is_device_local_setting(queryset.model._meta.label_lower, pk)]
    if not object_pks:
        return
    from system_settings.models import SyncEntityState
    now = timezone.now()
    device_id = get_device_id()
    label = queryset.model._meta.label_lower
    # Stable lock order also handles repeated keys from joined querysets.
    states = [SyncEntityState(model_label=label, object_pk=key, revision_at=now,
                              origin_device=device_id, is_deleted=False)
              for key in sorted({str(pk) for pk in object_pks})]
    SyncEntityState.objects.bulk_create(
        states, batch_size=500, update_conflicts=True, unique_fields=['model_label', 'object_pk'],
        update_fields=['revision_at', 'origin_device', 'is_deleted', 'updated_at'],
    )

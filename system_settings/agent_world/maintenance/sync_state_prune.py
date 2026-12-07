"""Tombstone-free batch deletion and orphan SyncEntityState reclamation."""
from datetime import timedelta
from django.apps import apps
from django.db.models import Exists, OuterRef
from django.utils import timezone

from system_settings.models import SyncEntityState
from system_settings.sync_state import LOCAL_ONLY_MODEL_LABELS, PERMANENT_DELETE_HASH_PREFIX, suspend_tracking
from .cold_archive import export_rows_to_cold_archive


def delete_with_sync_state(model, pks, *, chunk_size: int = 5000, cold_domain: str | None = None) -> int:
    """Optionally export to JSONL.gz cold archive, then delete rows without tombstones and prune SyncEntityState."""
    ordered = sorted({str(pk) for pk in pks if pk is not None and str(pk) != ''})
    if not ordered:
        return 0
    if cold_domain:
        export_rows_to_cold_archive(cold_domain, model, ordered, chunk_size=min(2000, chunk_size))
    label = model._meta.label_lower
    pk_field = model._meta.pk.attname
    deleted_total = 0
    for start in range(0, len(ordered), chunk_size):
        chunk = ordered[start:start + chunk_size]
        with suspend_tracking():
            deleted, _ = model.objects.filter(**{f'{pk_field}__in': chunk}).delete()
        SyncEntityState.objects.filter(model_label=label, object_pk__in=chunk).delete()
        deleted_total += deleted
    return deleted_total


def prune_sync_entity_states(*, tombstone_days: int = 30, max_rows: int = 50000,
                             dry_run: bool = False, now=None) -> dict:
    """Reclaim SyncEntityState rows for local-only models, stale tombstones, and orphan rows."""
    current_now = now or timezone.now()
    tombstone_cutoff = current_now - timedelta(days=max(7, int(tombstone_days)))
    remaining = max(1, int(max_rows))
    removed_local_only = 0
    removed_tombstones = 0
    removed_orphans = 0

    # 1. Remove tracking rows for models now marked local-only (e.g., agenttokenusage).
    local_qs = SyncEntityState.objects.filter(model_label__in=LOCAL_ONLY_MODEL_LABELS)
    if dry_run:
        removed_local_only = local_qs.count()
    else:
        while remaining > 0:
            chunk = list(local_qs.values_list('pk', flat=True)[:min(5000, remaining)])
            if not chunk:
                break
            deleted, _ = local_qs.filter(pk__in=chunk).delete()
            removed_local_only += deleted
            remaining -= deleted

    # 2. Remove aged deletion tombstones (single-machine / past retention window).
    tombstone_qs = SyncEntityState.objects.filter(
        is_deleted=True, updated_at__lt=tombstone_cutoff,
    ).exclude(content_hash__startswith=PERMANENT_DELETE_HASH_PREFIX)
    if dry_run:
        removed_tombstones = tombstone_qs.count()
    else:
        while remaining > 0:
            chunk = list(tombstone_qs.values_list('pk', flat=True)[:min(5000, remaining)])
            if not chunk:
                break
            deleted, _ = tombstone_qs.filter(pk__in=chunk).delete()
            removed_tombstones += deleted
            remaining -= deleted

    # 3. Remove active (is_deleted=False) SyncEntityState rows whose target record no longer exists.
    tracked_labels = list(
        SyncEntityState.objects.filter(is_deleted=False)
        .exclude(model_label__in=LOCAL_ONLY_MODEL_LABELS)
        .values_list('model_label', flat=True)
        .distinct()
    )
    for label in tracked_labels:
        if not dry_run and remaining <= 0:
            break
        if '.' not in label:
            continue
        app_label, model_name = label.split('.', 1)
        try:
            model = apps.get_model(app_label, model_name)
        except LookupError:
            continue
        # PostgreSQL cannot compare a UUID directly with SyncEntityState.object_pk (CharField).
        pk_field = model._meta.pk
        if pk_field.get_internal_type() not in ('CharField', 'SlugField'):
            continue
        live_subquery = model.objects.filter(**{pk_field.attname: OuterRef('object_pk')})
        orphan_qs = (
            SyncEntityState.objects.filter(model_label=label, is_deleted=False)
            .annotate(_exists=Exists(live_subquery))
            .filter(_exists=False)
        )
        if dry_run:
            removed_orphans += orphan_qs.count()
        else:
            while remaining > 0:
                chunk = list(orphan_qs.values_list('pk', flat=True)[:min(5000, remaining)])
                if not chunk:
                    break
                deleted, _ = SyncEntityState.objects.filter(pk__in=chunk).delete()
                removed_orphans += deleted
                remaining -= deleted

    return {
        'removed_local_only': removed_local_only,
        'removed_tombstones': removed_tombstones,
        'removed_orphans': removed_orphans,
        'total_removed': removed_local_only + removed_tombstones + removed_orphans,
        'has_more': (not dry_run) and remaining <= 0,
    }

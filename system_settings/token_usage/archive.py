"""Roll up aged AgentTokenUsage rows into synchronized daily summaries and prune raw details."""
from datetime import datetime, time, timedelta
from django.db import transaction
from django.db.models import Min
from django.utils import timezone

from system_settings.agent_world.farm_gate import guarded_write
from system_settings.agent_world.life_time import SHANGHAI, local_time, storage_time
from system_settings.models import SyncEntityState
from system_settings.sync_state import suspend_tracking
from .models import AgentTokenUsage, AgentTokenUsageDaily, daily_usage_id
from .rollup import daily_totals, merge_request_facts, request_fact

DEFAULT_TOKEN_DETAIL_RETENTION_DAYS = 30
TOKEN_USAGE_LABEL = 'system_settings.agenttokenusage'


def _is_decision_model_row(row: dict) -> bool:
    model_key = str(row.get('model_key') or '')
    provider_key = str(row.get('provider_key') or '')
    provider_name = str(row.get('provider_name') or '')
    model_name = str(row.get('model_name') or '')
    return (
        model_key.startswith('decision:')
        or provider_key.startswith('decision:')
        or provider_name.lower() == 'typesafe jev'
        or model_name.lower().startswith('jev-')
    )


def _delete_raw_ids(ids: list[str], chunk_size: int = 5000) -> int:
    deleted_total = 0
    for start in range(0, len(ids), chunk_size):
        chunk = ids[start:start + chunk_size]
        with suspend_tracking():
            deleted, _ = AgentTokenUsage.objects.filter(pk__in=chunk).delete()
        SyncEntityState.objects.filter(model_label=TOKEN_USAGE_LABEL, object_pk__in=chunk).delete()
        deleted_total += deleted
    return deleted_total


def _day_bounds(day):
    start = storage_time(datetime.combine(day, time.min, SHANGHAI))
    end = storage_time(datetime.combine(day + timedelta(days=1), time.min, SHANGHAI))
    return start, end


def _archive_single_day(rows, day, *, dry_run: bool = False) -> dict:
    start, end = _day_bounds(day)
    day_qs = rows.filter(started_at__gte=start, started_at__lt=end)
    fields = (
        'id', 'owner_key', 'agent_key', 'agent_name', 'task_key', 'task_name',
        'record_key', 'purpose', 'model_key', 'model_name', 'provider_key', 'provider_name',
        'status', 'input_tokens', 'output_tokens', 'total_tokens', 'cached_tokens',
        'reasoning_tokens', 'usage_complete', 'started_at', 'updated_at',
    )
    with transaction.atomic():
        groups = {}
        source = day_qs if dry_run else day_qs.select_for_update()
        for row in source.order_by('started_at', 'id').values(*fields).iterator(chunk_size=2000):
            key = (row['owner_key'], row['agent_key'], row['task_key'], row['purpose'])
            names, facts = groups.setdefault(key, ({}, {}))
            for name in ('agent_name', 'task_name'):
                if row[name]:
                    names[name] = row[name]
            facts[row['id']] = request_fact(row, decision=_is_decision_model_row(row))

        ids = []
        written = 0
        skipped = 0
        for (owner_key, agent_key, task_key, purpose), (names, facts) in groups.items():
            pk = daily_usage_id(owner_key, day.isoformat(), agent_key, task_key, purpose)
            existing = AgentTokenUsageDaily.objects.filter(pk=pk).first()
            if existing and existing.request_count and not existing.request_facts:
                # An older aggregate cannot prove whether these requests were already counted.
                skipped += len(facts)
                continue
            ids.extend(facts)
            written += 1
            if dry_run:
                continue
            merged = merge_request_facts(existing.request_facts if existing else {}, facts)
            defaults = dict(owner_key=owner_key, day=day, agent_key=agent_key, task_key=task_key,
                            purpose=purpose, request_facts=merged, **names, **daily_totals(merged))
            AgentTokenUsageDaily.objects.update_or_create(pk=pk, defaults=defaults)
        return {
            'rows': len(ids) if dry_run else _delete_raw_ids(ids),
            'groups': written,
            'skipped_unverifiable': skipped,
        }


@guarded_write
def archive_token_usage_batch(*, retention_days: int = DEFAULT_TOKEN_DETAIL_RETENTION_DAYS, owner: str | None = None,
                              max_days: int = 7, dry_run: bool = False, now=None) -> dict:
    """Archive complete Shanghai calendar days strictly older than retention_days."""
    current_now = now or timezone.now()
    cutoff_day = local_time(current_now).date() - timedelta(days=max(1, int(retention_days)))
    cutoff_dt = storage_time(datetime.combine(cutoff_day, time.min, SHANGHAI))

    rows = AgentTokenUsage.objects.all()
    if owner is not None:
        rows = rows.filter(owner_key=owner)
    oldest_at = rows.filter(started_at__lt=cutoff_dt).aggregate(first=Min('started_at'))['first']
    if oldest_at is None:
        return {
            'days_archived': 0,
            'rows_deleted': 0,
            'daily_rows_upserted': 0,
            'skipped_unverifiable': 0,
            'has_more': False,
            'cutoff_day': cutoff_day.isoformat(),
        }

    candidate_days = []
    cursor_day = local_time(oldest_at).date()
    while cursor_day < cutoff_day and len(candidate_days) < max_days:
        start, end = _day_bounds(cursor_day)
        if rows.filter(started_at__gte=start, started_at__lt=end).exists():
            candidate_days.append(cursor_day)
        cursor_day += timedelta(days=1)

    days_archived = 0
    rows_deleted = 0
    daily_rows_upserted = 0
    skipped_unverifiable = 0
    for day in candidate_days:
        outcome = _archive_single_day(rows, day, dry_run=dry_run)
        skipped_unverifiable += outcome['skipped_unverifiable']
        if outcome['rows']:
            days_archived += 1
            rows_deleted += outcome['rows']
            daily_rows_upserted += outcome['groups']

    if dry_run:
        has_more = cursor_day < cutoff_day and rows.filter(
            started_at__gte=_day_bounds(cursor_day)[0], started_at__lt=cutoff_dt,
        ).exists()
    else:
        has_more = rows.filter(started_at__lt=cutoff_dt).exists()

    return {
        'days_archived': days_archived,
        'rows_deleted': rows_deleted,
        'daily_rows_upserted': daily_rows_upserted,
        'has_more': has_more,
        'skipped_unverifiable': skipped_unverifiable,
        'cutoff_day': cutoff_day.isoformat(),
    }

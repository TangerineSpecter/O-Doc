"""Conclusion-preserving pruning for Social process logs and settled WorldChange history.

SocialRelation retains the current affinity/familiarity/band conclusion, while ResidentAnalyticsDay
preserves historical daily counts. Pairs touched by any SocialTheatreEvent keep their full SocialEvent
chain so theatre deletion replay remains 100% lossless. WorldChange rows strictly older than the
earliest unsettled month (and unrelated to current-month posts) are retired after monthly settlement.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from anthology.models import Anthology
from ..analytics.archive import sealed_days_for
from ..farm_gate import guarded_write
from ..life_time import SHANGHAI, local_time, storage_time
from ..models import WorldChange, WorldIncomeConfig, WorldMonthSettlement
from ..ranking import month_cutoff
from ..social_models import SocialEvent, SocialInbox, SocialOpportunity
from ..social_sync import checkpoint_all as checkpoint_social
from .sync_state_prune import delete_with_sync_state


def _cutoff_for(retention_days: int, now=None):
    current_now = now or timezone.now()
    cutoff_day = local_time(current_now).date() - timedelta(days=max(2, int(retention_days)))
    cutoff_dt = storage_time(datetime.combine(cutoff_day, time.min, SHANGHAI))
    return cutoff_day, cutoff_dt


def _sealed_owner_days(owner_days: list[tuple[str, object]], *, dry_run: bool) -> dict[str, set]:
    by_owner: dict[str, set] = {}
    for oid, day in owner_days:
        if oid and day is not None:
            by_owner.setdefault(oid, set()).add(day)
    return {
        oid: sealed_days_for(oid, days)
        for oid, days in by_owner.items()
    }


@guarded_write
def archive_social_history(*, owner: str | None = None, retention_days: int = 3,
                           max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged sealed SocialOpportunity, handled SocialInbox, and non-theatre SocialEvent rows."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)

    # 1. Terminal aged sealed SocialOpportunity rows.
    opp_qs = SocialOpportunity.objects.exclude(status__in=('pending', 'running')).filter(updated_at__lt=cutoff_dt)
    if owner is not None:
        opp_qs = opp_qs.filter(owner_id=owner)
    opp_candidates = list(opp_qs.order_by('updated_at', 'pk').values('id', 'owner_id', 'updated_at')[:max_rows])

    # 2. Handled / invalid aged sealed SocialInbox rows.
    inbox_qs = SocialInbox.objects.exclude(status__in=('pending', 'deferred')).filter(updated_at__lt=cutoff_dt)
    if owner is not None:
        inbox_qs = inbox_qs.filter(owner_id=owner)
    inbox_candidates = list(inbox_qs.order_by('updated_at', 'pk').values('id', 'owner_id', 'updated_at')[:max_rows])

    # 3. Aged sealed SocialEvent rows whose (owner, actor, counterpart) pair has NO theatre:* events.
    theatre_qs = SocialEvent.objects.filter(source_key__startswith='theatre:')
    if owner is not None:
        theatre_qs = theatre_qs.filter(owner_id=owner)
    theatre_pairs = set(theatre_qs.values_list('owner_id', 'actor_id', 'counterpart_id'))

    ev_qs = SocialEvent.objects.filter(created_at__lt=cutoff_dt).exclude(source_key__startswith='theatre:')
    if owner is not None:
        ev_qs = ev_qs.filter(owner_id=owner)
    ev_candidates: list[dict] = []
    for row in ev_qs.order_by('created_at', 'pk').values('id', 'owner_id', 'actor_id', 'counterpart_id', 'created_at').iterator(chunk_size=2000):
        if (row['owner_id'], row['actor_id'], row['counterpart_id']) in theatre_pairs:
            continue
        ev_candidates.append(row)
        if len(ev_candidates) >= max_rows:
            break

    sealed = _sealed_owner_days(
        [
            *[(r['owner_id'], local_time(r['updated_at']).date()) for r in opp_candidates if r['updated_at']],
            *[(r['owner_id'], local_time(r['updated_at']).date()) for r in inbox_candidates if r['updated_at']],
            *[(r['owner_id'], local_time(r['created_at']).date()) for r in ev_candidates if r['created_at']],
        ],
        dry_run=dry_run,
    )

    opp_pks = [
        r['id'] for r in opp_candidates
        if r['updated_at'] and local_time(r['updated_at']).date() in sealed.get(r['owner_id'], set())
    ]
    inbox_pks = [
        r['id'] for r in inbox_candidates
        if r['updated_at'] and local_time(r['updated_at']).date() in sealed.get(r['owner_id'], set())
    ]
    ev_pks = [
        r['id'] for r in ev_candidates
        if r['created_at'] and local_time(r['created_at']).date() in sealed.get(r['owner_id'], set())
    ]

    if dry_run:
        return {
            'opportunities_deleted': len(opp_pks),
            'inbox_deleted': len(inbox_pks),
            'events_deleted': len(ev_pks),
            'cutoff_day': cutoff_day.isoformat(),
        }

    if not opp_pks and not inbox_pks and not ev_pks:
        return {
            'opportunities_deleted': 0,
            'inbox_deleted': 0,
            'events_deleted': 0,
            'cutoff_day': cutoff_day.isoformat(),
        }

    with transaction.atomic():
        opp_deleted = delete_with_sync_state(SocialOpportunity, opp_pks, cold_domain='social')
        inbox_deleted = delete_with_sync_state(SocialInbox, inbox_pks, cold_domain='social')
        ev_deleted = delete_with_sync_state(SocialEvent, ev_pks, cold_domain='social')
        if opp_deleted or inbox_deleted or ev_deleted:
            checkpoint_social()

    return {
        'opportunities_deleted': opp_deleted,
        'inbox_deleted': inbox_deleted,
        'events_deleted': ev_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }


def _safe_world_change_cutoff(now):
    """Return the earliest datetime strictly before which all past months are already settled."""
    local_now = local_time(now)
    current_month_start = storage_time(datetime(local_now.year, local_now.month, 1, 0, 0, tzinfo=SHANGHAI))

    first_cfg = WorldIncomeConfig.objects.order_by('effective_at', 'id').first()
    if first_cfg is None:
        return current_month_start

    collections = list(Anthology.objects.filter(type='agent', is_valid=True).values_list('coll_id', flat=True))
    if not collections:
        return current_month_start

    existing = set(WorldMonthSettlement.objects.values_list('pk', flat=True))
    start = first_cfg.effective_at
    month = (start.astimezone(SHANGHAI) if start.tzinfo else start).strftime('%Y-%m')
    while local_time(month_cutoff(month)) <= local_now:
        if any(f'{coll}:{month}' not in existing for coll in collections):
            year_i, mon_i = (int(part) for part in month.split('-'))
            return storage_time(datetime(year_i, mon_i, 1, 0, 0, tzinfo=SHANGHAI))
        month = local_time(month_cutoff(month)).strftime('%Y-%m')
    return current_month_start


@guarded_write
def archive_world_changes(*, owner: str | None = None, max_rows: int = 20000,
                          dry_run: bool = False, now=None) -> dict:
    """Prune settled past-month WorldChange rows (global table; skipped for owner-scoped runs)."""
    current_now = now or timezone.now()
    if owner is not None:
        return {'world_changes_deleted': 0, 'skipped_shared': True}

    safe_cutoff = _safe_world_change_cutoff(current_now)
    cutoff_iso = local_time(safe_cutoff).strftime('%Y-%m')

    # Protect any post created in or after the safe_cutoff month (and comments/ratings targeting such posts).
    recent_post_ids: set[str] = set()
    for row in WorldChange.objects.filter(kind='post').values('object_id', 'payload').iterator(chunk_size=2000):
        payload = row['payload'] if isinstance(row['payload'], dict) else {}
        raw_dt = payload.get('created_at')
        if raw_dt:
            parsed = parse_datetime(str(raw_dt))
            if parsed is not None:
                parsed_local = parsed.astimezone(SHANGHAI) if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)
                if parsed_local.strftime('%Y-%m') >= cutoff_iso:
                    recent_post_ids.add(str(row['object_id']))

    candidates = list(
        WorldChange.objects.filter(occurred_at__lt=safe_cutoff)
        .order_by('occurred_at', 'pk')
        .values('id', 'kind', 'object_id', 'payload')[:max_rows]
    )
    retire_pks: list[int] = []
    for row in candidates:
        if row['kind'] == 'post' and str(row['object_id']) in recent_post_ids:
            continue
        payload = row['payload'] if isinstance(row['payload'], dict) else {}
        if row['kind'] in ('comment', 'rating') and str(payload.get('post_id') or '') in recent_post_ids:
            continue
        retire_pks.append(row['id'])

    if dry_run:
        return {'world_changes_deleted': len(retire_pks), 'cutoff_month': cutoff_iso}

    deleted = delete_with_sync_state(WorldChange, retire_pks, cold_domain='world_change')
    return {'world_changes_deleted': deleted, 'cutoff_month': cutoff_iso}

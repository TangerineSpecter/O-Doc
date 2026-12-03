"""Rolling retention pruners for market, farm, life, WorldAction, run records, and work activities."""
from datetime import datetime, time, timedelta
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.fields.json import KT
from django.utils import timezone

from system_settings.models import AgentActivity, AgentRunRecord, WorldAction
from ..analytics.archive import enqueue, sealed_days_for
from ..combat.models import Exploration
from ..farm_gate import guarded
from ..farm_models import AgentFarm, FarmOperation
from ..life_models import LifeCycle, LifeInterleavingState, LifeItem, LifeRevision
from ..life_time import SHANGHAI, local_time, storage_time
from ..lottery_models import LotteryTicket
from ..market_models import MarketListing, MarketSession, MarketTransaction
from ..models import WorldLedger
from .ledger_archive import _active_owners, _globally_sealed_days
from .sync_state_prune import delete_with_sync_state


def _cutoff_for(retention_days: int, now=None):
    current_now = now or timezone.now()
    cutoff_day = local_time(current_now).date() - timedelta(days=max(2, int(retention_days)))
    return cutoff_day, storage_time(datetime.combine(cutoff_day, time.min, SHANGHAI))


def _sealed_owner_days(rows_owner_day: list[tuple[str, object]], *, dry_run: bool = False) -> dict[str, set]:
    by_owner: dict[str, set] = {}
    for owner_id, day in rows_owner_day:
        if owner_id:
            by_owner.setdefault(owner_id, set()).add(day)
    result: dict[str, set] = {}
    for oid, days in by_owner.items():
        sealed = sealed_days_for(oid, days)
        missing = days - sealed
        if missing and not dry_run:
            enqueue(oid, sorted(missing))
        result[oid] = sealed
    return result


@guarded
def archive_market_details(*, owner: str | None = None, retention_days: int = 14,
                           max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged closed market transactions, sessions, and non-active listings after sealing & ledger folding."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)

    # 1. MarketTransaction: non-active session, older than cutoff, sealed day, and no live WorldLedger dependency.
    live_ledger_tx_ids = set(
        WorldLedger.objects.exclude(kind='opening')
        .filter(snapshot__has_key='market_transaction_id')
        .values_list('snapshot__market_transaction_id', flat=True)
    )
    tx_qs = MarketTransaction.objects.filter(
        created_at__lt=cutoff_dt,
    ).exclude(session__status='active')
    if owner is not None:
        tx_qs = tx_qs.filter(owner_id=owner)
    tx_candidates = list(tx_qs.order_by('created_at', 'pk').values('id', 'owner_id', 'created_at')[:max_rows])
    sealed_tx = _sealed_owner_days(
        [(r['owner_id'], local_time(r['created_at']).date()) for r in tx_candidates], dry_run=dry_run,
    )
    tx_pks = [
        r['id'] for r in tx_candidates
        if str(r['id']) not in live_ledger_tx_ids
        and local_time(r['created_at']).date() in sealed_tx.get(r['owner_id'], set())
    ]

    # 2. MarketListing: non-active, updated_at < cutoff, sealed day.
    listing_qs = MarketListing.objects.exclude(status='active').filter(updated_at__lt=cutoff_dt)
    if owner is not None:
        listing_qs = listing_qs.filter(owner_id=owner)
    listing_candidates = list(
        listing_qs.order_by('updated_at', 'pk').values('id', 'owner_id', 'created_at', 'updated_at')[:max_rows]
    )
    sealed_list = _sealed_owner_days(
        [
            (r['owner_id'], local_time(dt).date())
            for r in listing_candidates for dt in (r['created_at'], r['updated_at']) if dt is not None
        ],
        dry_run=dry_run,
    )
    listing_pks = [
        r['id'] for r in listing_candidates
        if local_time(r['created_at']).date() in sealed_list.get(r['owner_id'], set())
        and local_time(r['updated_at']).date() in sealed_list.get(r['owner_id'], set())
    ]

    if dry_run:
        # Estimate sessions that will become empty once tx_pks are removed.
        tx_pk_set = set(tx_pks)
        sess_qs = MarketSession.objects.exclude(status='active').filter(created_at__lt=cutoff_dt)
        if owner is not None:
            sess_qs = sess_qs.filter(owner_id=owner)
        remaining_sess_ids = set(
            MarketTransaction.objects.exclude(pk__in=tx_pk_set).values_list('session_id', flat=True).distinct()
        )
        sess_candidates = list(
            sess_qs.exclude(pk__in=remaining_sess_ids).values('id', 'owner_id', 'created_at')[:max_rows]
        )
        sealed_sess = _sealed_owner_days(
            [(r['owner_id'], local_time(r['created_at']).date()) for r in sess_candidates], dry_run=True,
        )
        sess_count = sum(
            1 for r in sess_candidates
            if local_time(r['created_at']).date() in sealed_sess.get(r['owner_id'], set())
        )
        return {
            'transactions_deleted': len(tx_pks),
            'sessions_deleted': sess_count,
            'listings_deleted': len(listing_pks),
            'cutoff_day': cutoff_day.isoformat(),
        }

    with transaction.atomic():
        tx_deleted = delete_with_sync_state(MarketTransaction, tx_pks)

        # 3. MarketSession: non-active, older than cutoff, sealed day, ZERO remaining MarketTransaction (PROTECT FK).
        has_tx = MarketTransaction.objects.filter(session_id=OuterRef('pk'))
        sess_qs = (
            MarketSession.objects.exclude(status='active')
            .filter(created_at__lt=cutoff_dt)
            .annotate(_has_tx=Exists(has_tx))
            .filter(_has_tx=False)
        )
        if owner is not None:
            sess_qs = sess_qs.filter(owner_id=owner)
        sess_candidates = list(sess_qs.order_by('created_at', 'pk').values('id', 'owner_id', 'created_at')[:max_rows])
        sealed_sess = _sealed_owner_days(
            [(r['owner_id'], local_time(r['created_at']).date()) for r in sess_candidates], dry_run=False,
        )
        sess_pks = [
            r['id'] for r in sess_candidates
            if local_time(r['created_at']).date() in sealed_sess.get(r['owner_id'], set())
        ]
        sess_deleted = delete_with_sync_state(MarketSession, sess_pks)
        listing_deleted = delete_with_sync_state(MarketListing, listing_pks)

    return {
        'transactions_deleted': tx_deleted,
        'sessions_deleted': sess_deleted,
        'listings_deleted': listing_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }


@guarded
def archive_farm_operations(*, owner: str | None = None, retention_days: int = 14,
                            max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged FarmOperation records after sealing, protecting keys referenced in AgentFarm.state."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    farms_qs = AgentFarm.objects.all()
    if owner is not None:
        farms_qs = farms_qs.filter(owner_id=owner)
    protected_keys: set[str] = set()
    for state in farms_qs.values_list('state', flat=True):
        if isinstance(state, dict):
            for key in state.get('operation_keys', []) or []:
                if key:
                    protected_keys.add(str(key))

    qs = FarmOperation.objects.filter(created_at__lt=cutoff_dt).select_related('farm')
    if owner is not None:
        qs = qs.filter(farm__owner_id=owner)
    candidates = list(qs.order_by('created_at', 'pk').values('id', 'farm__owner_id', 'created_at')[:max_rows])
    sealed = _sealed_owner_days(
        [(r['farm__owner_id'], local_time(r['created_at']).date()) for r in candidates], dry_run=dry_run,
    )
    pks = [
        r['id'] for r in candidates
        if str(r['id']) not in protected_keys
        and local_time(r['created_at']).date() in sealed.get(r['farm__owner_id'], set())
    ]
    if dry_run:
        return {'farm_operations_deleted': len(pks), 'cutoff_day': cutoff_day.isoformat()}
    with transaction.atomic():
        deleted = delete_with_sync_state(FarmOperation, pks)
    return {'farm_operations_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}


@guarded
def archive_life_details(*, owner: str | None = None, retention_days: int = 14,
                         max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged terminal LifeItem rows, their LifeRevision diffs, and unreferenced LifeCycle rows."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    protected_item_ids = set(
        LifeInterleavingState.objects.exclude(item_id__isnull=True).values_list('item_id', flat=True)
    )
    item_qs = LifeItem.objects.filter(
        status__in=('completed', 'rest', 'done', 'skipped', 'cancelled', 'failed'),
        scheduled_at__lt=cutoff_dt,
    ).exclude(pk__in=protected_item_ids).exclude(context__has_key='adventure_reservation_id').filter(
        ~Exists(LotteryTicket.objects.filter(life_item_id=OuterRef('pk'))),
    )
    if owner is not None:
        item_qs = item_qs.filter(owner_id=owner)
    item_pks = list(item_qs.order_by('scheduled_at', 'pk').values_list('id', flat=True)[:max_rows])
    rev_pks = list(LifeRevision.objects.filter(item_id__in=item_pks).values_list('id', flat=True)) if item_pks else []

    if dry_run:
        has_live_item = LifeItem.objects.filter(cycle_id=OuterRef('pk')).exclude(pk__in=item_pks)
        cycle_qs = LifeCycle.objects.filter(ends_at__lt=cutoff_dt).annotate(_used=Exists(has_live_item)).filter(_used=False)
        if owner is not None:
            cycle_qs = cycle_qs.filter(owner_id=owner)
        return {
            'life_items_deleted': len(item_pks),
            'life_revisions_deleted': len(rev_pks),
            'life_cycles_deleted': cycle_qs.count(),
            'cutoff_day': cutoff_day.isoformat(),
        }

    with transaction.atomic():
        revs_deleted = delete_with_sync_state(LifeRevision, rev_pks)
        items_deleted = delete_with_sync_state(LifeItem, item_pks)
        has_live_item = LifeItem.objects.filter(cycle_id=OuterRef('pk'))
        cycle_qs = LifeCycle.objects.filter(ends_at__lt=cutoff_dt).annotate(_used=Exists(has_live_item)).filter(_used=False)
        if owner is not None:
            cycle_qs = cycle_qs.filter(owner_id=owner)
        cycle_pks = list(cycle_qs.order_by('ends_at', 'pk').values_list('id', flat=True)[:max_rows])
        cycles_deleted = delete_with_sync_state(LifeCycle, cycle_pks)

    return {
        'life_items_deleted': items_deleted,
        'life_revisions_deleted': revs_deleted,
        'life_cycles_deleted': cycles_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }


@guarded
def archive_world_actions(*, owner: str | None = None, retention_days: int = 7, max_rows: int = 20000,
                          dry_run: bool = False, now=None) -> dict:
    """Prune aged completed WorldAction rows beyond the stamina replay horizon, keeping photo/pending-notification rows."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    qs = (
        WorldAction.objects.filter(
            status__in=('success', 'failed', 'skipped'),
            effects_done=True,
            created_at__lt=cutoff_dt,
        )
        .filter(Q(consumed_at__isnull=True) | Q(consumed_at__lt=cutoff_dt))
        .exclude(snapshot__has_key='photo')
        .exclude(snapshot__contains={'notification_pending': True})
    )
    if owner is not None:
        qs = qs.filter(snapshot__owner_id=owner)
    pks = list(qs.order_by('created_at', 'pk').values_list('id', flat=True)[:max_rows])
    if dry_run:
        return {'world_actions_deleted': len(pks), 'cutoff_day': cutoff_day.isoformat()}
    with transaction.atomic():
        deleted = delete_with_sync_state(WorldAction, pks)
    return {'world_actions_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}


@guarded
def archive_run_records(*, owner: str | None = None, retention_days: int = 14,
                        max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged finished AgentRunRecord rows after sealing, keeping parent records of retained follow-ups."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    if owner is not None:
        # An execution record can be associated with several residents and has no owner key.
        return {'run_records_deleted': 0, 'cutoff_day': cutoff_day.isoformat(), 'skipped_shared': True}
    owners = _active_owners(owner)
    retained_parent_ids = set(
        AgentRunRecord.objects.filter(started_at__gte=cutoff_dt, parent_record_id__isnull=False)
        .values_list('parent_record_id', flat=True)
    )
    life_selection = LifeItem.objects.alias(
        selection_id=KT('context__interleaving__selection_record_id'),
    ).filter(selection_id=OuterRef('pk'))
    candidates = list(
        AgentRunRecord.objects.filter(status__in=('success', 'failed'), started_at__lt=cutoff_dt)
        .exclude(pk__in=retained_parent_ids)
        .filter(
            ~Exists(Exploration.objects.filter(record_id=OuterRef('pk'))),
            ~Exists(LifeItem.objects.filter(record_id=OuterRef('pk'))),
            ~Exists(life_selection),
        )
        .order_by('started_at', 'pk')
        .values('id', 'started_at')[:max_rows]
    )
    if not candidates:
        return {'run_records_deleted': 0, 'cutoff_day': cutoff_day.isoformat()}
    all_days = {local_time(r['started_at']).date() for r in candidates}
    sealed = _globally_sealed_days(all_days, owners, dry_run=dry_run)
    pks = [r['id'] for r in candidates if local_time(r['started_at']).date() in sealed]
    if dry_run:
        return {'run_records_deleted': len(pks), 'cutoff_day': cutoff_day.isoformat()}
    with transaction.atomic():
        deleted = delete_with_sync_state(AgentRunRecord, pks)
    return {'run_records_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}


@guarded
def archive_work_activities(*, owner: str | None = None, retention_days: int = 30,
                            max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged work-only AgentActivity rows while permanently retaining publications and interactions."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    owners = _active_owners(owner)
    activities = AgentActivity.objects.filter(activity_type='work', occurred_at__lt=cutoff_dt)
    if owner is not None:
        activities = activities.filter(metadata__owner_id=owner)
    candidates = list(
        activities.order_by('occurred_at', 'pk')
        .values('id', 'occurred_at')[:max_rows]
    )
    if not candidates:
        return {'work_activities_deleted': 0, 'cutoff_day': cutoff_day.isoformat()}
    all_days = {local_time(r['occurred_at']).date() for r in candidates}
    sealed = _globally_sealed_days(all_days, owners, dry_run=dry_run)
    pks = [r['id'] for r in candidates if local_time(r['occurred_at']).date() in sealed]
    if dry_run:
        return {'work_activities_deleted': len(pks), 'cutoff_day': cutoff_day.isoformat()}
    with transaction.atomic():
        deleted = delete_with_sync_state(AgentActivity, pks)
    return {'work_activities_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}

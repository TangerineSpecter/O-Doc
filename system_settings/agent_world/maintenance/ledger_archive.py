"""Balance-preserving carry-over folding for aged WorldLedger rows."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from user.models import UserProfile
from ..analytics.archive import enqueue, sealed_days_for
from ..farm_gate import guarded_write
from ..life_models import LifeItem
from ..life_time import SHANGHAI, local_time, storage_time
from ..lottery_models import LotteryRound
from ..market_models import MarketTransaction
from ..models import WorldLedger
from ..travel_models import TravelJourney
from .sync_state_prune import delete_with_sync_state

CARRYOVER_PREFIX = 'archive_carryover:'
# These entries are replayed or required individually during snapshot recovery.
REPLAYED_LEDGER_KINDS = ('opening', 'investment', 'farm', 'lottery', 'prize')


def _active_owners(owner: str | None = None) -> list[str]:
    if owner is not None:
        return [owner]
    return sorted(set(UserProfile.objects.exclude(userid='').values_list('userid', flat=True)))


def _globally_sealed_days(days: set, owners: list[str], *, dry_run: bool = False) -> set:
    if not days or not owners:
        return set()
    common: set | None = None
    for oid in owners:
        oid_sealed = sealed_days_for(oid, days)
        missing = days - oid_sealed
        if missing and not dry_run:
            enqueue(oid, sorted(missing))
        common = oid_sealed if common is None else (common & oid_sealed)
    return common or set()


def _protected_ledger_filters():
    active_tx_ids = set(
        MarketTransaction.objects.filter(session__status='active').values_list('pk', flat=True)
    )
    open_round_ids = set(
        LotteryRound.objects.filter(settled_at__isnull=True).values_list('pk', flat=True)
    )
    active_journey_ids = set(
        TravelJourney.objects.filter(status='active').values_list('pk', flat=True)
    )
    return active_tx_ids, open_round_ids, active_journey_ids


def _is_protected_entry(kind: str, snapshot, active_tx_ids: set, open_round_ids: set, active_journey_ids: set) -> bool:
    if kind == 'opening':
        return True
    snap = snapshot if isinstance(snapshot, dict) else {}
    if snap.get('market_transaction_id') and str(snap['market_transaction_id']) in active_tx_ids:
        return True
    if kind == 'lottery' and snap.get('round_id') and str(snap['round_id']) in open_round_ids:
        return True
    if snap.get('journey_id') and str(snap['journey_id']) in active_journey_ids:
        return True
    return False


def fold_agent_ledger_rows_in_tx(agent_id: str, pks: list[str], cutoff_dt) -> int:
    """Fold specific non-opening WorldLedger rows for one agent inside an active transaction, asserting exact balance."""
    if not pks:
        return 0
    before_total = (
        WorldLedger.objects.filter(agent_id=agent_id).aggregate(total=Sum('amount'))['total']
        or Decimal('0')
    )
    live_rows = list(
        WorldLedger.objects.select_for_update()
        .filter(pk__in=pks, agent_id=agent_id)
        .exclude(kind='opening')
        .values('id', 'agent_name', 'amount', 'created_at')
    )
    if not live_rows:
        return 0
    delta = sum((Decimal(str(r['amount'])) for r in live_rows), Decimal('0'))
    latest_name = next((r['agent_name'] for r in reversed(live_rows) if r['agent_name']), '')
    latest_day = max(local_time(r['created_at']).date() for r in live_rows).isoformat()

    carry_pk = f'{CARRYOVER_PREFIX}{agent_id}'
    carry = WorldLedger.objects.select_for_update().filter(pk=carry_pk).first()
    if carry is None:
        WorldLedger.objects.create(
            id=carry_pk,
            agent_id=agent_id,
            agent_name=latest_name,
            kind='opening',
            amount=delta,
            snapshot={
                'archive_carryover': True,
                'archived_count': len(live_rows),
                'archived_through': latest_day,
            },
            created_at=cutoff_dt,
        )
    else:
        snap = dict(carry.snapshot) if isinstance(carry.snapshot, dict) else {}
        prev_through = str(snap.get('archived_through') or '')
        snap['archive_carryover'] = True
        snap['archived_count'] = int(snap.get('archived_count') or 0) + len(live_rows)
        snap['archived_through'] = max(prev_through, latest_day)
        carry.amount = Decimal(str(carry.amount)) + delta
        if latest_name:
            carry.agent_name = latest_name
        carry.snapshot = snap
        carry.save(update_fields=['amount', 'agent_name', 'snapshot'])

    deleted = delete_with_sync_state(WorldLedger, [r['id'] for r in live_rows], cold_domain='ledger')

    after_total = (
        WorldLedger.objects.filter(agent_id=agent_id).aggregate(total=Sum('amount'))['total']
        or Decimal('0')
    )
    if after_total != before_total:
        raise RuntimeError(
            f'账本结转余额校验失败 agent={agent_id}: before={before_total} after={after_total}'
        )
    return deleted


@guarded_write
def archive_world_ledger(*, owner: str | None = None, retention_days: int = 14,
                         dry_run: bool = False, now=None) -> dict:
    """Fold aged WorldLedger entries into one kind='opening' carry-over row per agent with strict balance assertion."""
    current_now = now or timezone.now()
    cutoff_day = local_time(current_now).date() - timedelta(days=max(2, int(retention_days)))
    cutoff_dt = storage_time(datetime.combine(cutoff_day, time.min, SHANGHAI))
    owners = _active_owners()

    candidate_qs = WorldLedger.objects.filter(created_at__lt=cutoff_dt).exclude(kind__in=REPLAYED_LEDGER_KINDS)
    if owner is not None:
        # Ownerless entries belong to the shared ledger. An account run cannot fold them.
        candidate_qs = candidate_qs.filter(snapshot__owner_id=owner)
    life_debit_ids = {
        key
        for context in LifeItem.objects.filter(context__has_key='debit_keys').values_list('context', flat=True).iterator()
        for key in context.get('debit_keys', [])
    }
    from django.db.models import Exists, OuterRef
    from django.db.models.fields.json import KT

    live_market_tx = MarketTransaction.objects.filter(pk=OuterRef('_mtx_id'))
    candidates = list(
        candidate_qs.alias(_mtx_id=KT('snapshot__market_transaction_id'))
        .annotate(_has_live_mtx=Exists(live_market_tx))
        .exclude(pk__startswith='market:', _has_live_mtx=True)
        .exclude(pk__in=life_debit_ids)
        .values('id', 'agent_id', 'agent_name', 'kind', 'amount', 'snapshot', 'created_at')
    )
    if not candidates:
        return {
            'agents_folded': 0,
            'rows_folded': 0,
            'skipped_unsealed': 0,
            'skipped_protected': 0,
            'cutoff_day': cutoff_day.isoformat(),
        }

    all_days = {local_time(row['created_at']).date() for row in candidates}
    sealed = _globally_sealed_days(all_days, owners, dry_run=dry_run or owner is not None)
    if owner is not None and not dry_run:
        enqueue(owner, sorted(all_days - sealed_days_for(owner, all_days)))
    active_tx_ids, open_round_ids, active_journey_ids = _protected_ledger_filters()

    by_agent: dict[str, list[dict]] = {}
    skipped_unsealed = 0
    skipped_protected = 0
    for row in candidates:
        if _is_protected_entry(row['kind'], row['snapshot'], active_tx_ids, open_round_ids, active_journey_ids):
            skipped_protected += 1
            continue
        row_day = local_time(row['created_at']).date()
        if row_day not in sealed:
            skipped_unsealed += 1
            continue
        by_agent.setdefault(row['agent_id'], []).append(row)

    if dry_run:
        return {
            'agents_folded': len(by_agent),
            'rows_folded': sum(len(items) for items in by_agent.values()),
            'skipped_unsealed': skipped_unsealed,
            'skipped_protected': skipped_protected,
            'cutoff_day': cutoff_day.isoformat(),
        }

    agents_folded = 0
    rows_folded = 0
    for agent_id, rows in sorted(by_agent.items()):
        pks = [row['id'] for row in rows]
        with transaction.atomic():
            deleted = fold_agent_ledger_rows_in_tx(agent_id, pks, cutoff_dt)
            if deleted:
                agents_folded += 1
                rows_folded += deleted

    return {
        'agents_folded': agents_folded,
        'rows_folded': rows_folded,
        'skipped_unsealed': skipped_unsealed,
        'skipped_protected': skipped_protected,
        'cutoff_day': cutoff_day.isoformat(),
    }

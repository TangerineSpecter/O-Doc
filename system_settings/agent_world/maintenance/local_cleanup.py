"""Local-only operational table cleanup (never synced via WebDAV)."""
from datetime import datetime, time, timedelta
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from ..combat.models import CombatRuntime, EquipmentInstance, Exploration
from ..combat.party_models import AdventureParty
from ..farm_gate import guarded_write
from ..life_time import SHANGHAI, local_time, storage_time
from ..market_models import MarketListing
from ..market_plan_models import MarketDispositionTask, MarketNoBuy, MarketTick
from ..market_sync import refresh_restored_checkpoints as refresh_market_checkpoints
from .sync_state_prune import delete_with_sync_state


def _batch_delete(model, pks, chunk_size: int = 5000) -> int:
    total = 0
    pk_field = model._meta.pk.attname
    for start in range(0, len(pks), chunk_size):
        chunk = pks[start:start + chunk_size]
        deleted, _ = model.objects.filter(**{f'{pk_field}__in': chunk}).delete()
        total += deleted
    return total


@guarded_write
def cleanup_local_tables(*, retention_days: int = 7, max_rows: int = 20000,
                         dry_run: bool = False, now=None) -> dict:
    """Trim aged device-local MarketTick, MarketDispositionTask, orphan CombatRuntime, and orphan MarketNoBuy."""
    current_now = now or timezone.now()
    cutoff_day = local_time(current_now).date() - timedelta(days=max(1, int(retention_days)))
    cutoff_dt = storage_time(datetime.combine(cutoff_day, time.min, SHANGHAI))

    # 1. MarketTick older than retention_days
    tick_pks = list(
        MarketTick.objects.filter(created_at__lt=cutoff_dt)
        .order_by('created_at', 'pk')
        .values_list('id', flat=True)[:max_rows]
    )

    # 2. Completed or exhausted MarketDispositionTask older than retention_days
    disp_pks = list(
        MarketDispositionTask.objects.filter(updated_at__lt=cutoff_dt)
        .filter(Q(status='done') | Q(status='failed', attempts__gte=3))
        .order_by('updated_at', 'pk')
        .values_list('id', flat=True)[:max_rows]
    )

    # 3. Inactive orphan CombatRuntime rows whose Exploration/AdventureParty no longer exist
    live_run = Exploration.objects.filter(pk=OuterRef('pk'))
    live_party = AdventureParty.objects.filter(pk=OuterRef('pk'))
    runtime_pks = list(
        CombatRuntime.objects.filter(authorized=False, promotion_pending=False)
        .exclude(pk='combat-worker')
        .exclude(pk__startswith='auto:')
        .annotate(_has_run=Exists(live_run), _has_party=Exists(live_party))
        .filter(_has_run=False, _has_party=False)
        .values_list('id', flat=True)[:max_rows]
    )

    # 4. Stale MarketNoBuy rows: EquipmentInstance missing/sold (matches market_sync.py:175), OR aged (> retention)
    #    and no longer listed on any active MarketListing (keeps active-listing declines 100% intact).
    live_equip = EquipmentInstance.objects.filter(pk=OuterRef('equipment_id'), sold=False)
    active_listed_eq_ids = {
        str((item or {}).get('source', {}).get('equipment_id') or '')
        for item in MarketListing.objects.filter(status='active').values_list('item', flat=True).iterator(chunk_size=1000)
        if isinstance(item, dict) and isinstance(item.get('source'), dict) and item['source'].get('equipment_id')
    }
    orphan_nobuy_pks = list(
        MarketNoBuy.objects.annotate(_has_equip=Exists(live_equip))
        .filter(_has_equip=False)
        .values_list('id', flat=True)[:max_rows]
    )
    rem_budget = max(0, max_rows - len(orphan_nobuy_pks))
    unlisted_nobuy_pks = (
        list(
            MarketNoBuy.objects.annotate(_has_equip=Exists(live_equip))
            .filter(_has_equip=True, decided_at__lt=cutoff_dt)
            .exclude(equipment_id__in=active_listed_eq_ids)
            .values_list('id', flat=True)[:rem_budget]
        )
        if rem_budget > 0 else []
    )
    nobuy_pks = [*orphan_nobuy_pks, *unlisted_nobuy_pks]

    if dry_run:
        return {
            'market_ticks_deleted': len(tick_pks),
            'disposition_tasks_deleted': len(disp_pks),
            'combat_runtimes_deleted': len(runtime_pks),
            'orphan_no_buy_deleted': len(nobuy_pks),
            'performance_maintained': False,
            'cutoff_day': cutoff_day.isoformat(),
        }

    with transaction.atomic():
        ticks_deleted = _batch_delete(MarketTick, tick_pks)
        disp_deleted = _batch_delete(MarketDispositionTask, disp_pks)
        runtime_deleted = _batch_delete(CombatRuntime, runtime_pks)
        nobuy_deleted = delete_with_sync_state(MarketNoBuy, nobuy_pks, cold_domain='market')
        if nobuy_deleted:
            refresh_market_checkpoints()

    perf_ok = False
    try:
        from system_performance.storage import maintain as maintain_performance
        maintain_performance()
        perf_ok = True
    except Exception:
        perf_ok = False

    return {
        'market_ticks_deleted': ticks_deleted,
        'disposition_tasks_deleted': disp_deleted,
        'combat_runtimes_deleted': runtime_deleted,
        'orphan_no_buy_deleted': nobuy_deleted,
        'performance_maintained': perf_ok,
        'cutoff_day': cutoff_day.isoformat(),
    }

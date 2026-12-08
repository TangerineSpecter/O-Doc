"""Rolling retention pruners for market, farm, life, WorldAction, run records, and work activities."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, time, timedelta
from decimal import Decimal
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.fields.json import KT
from django.utils import timezone

from article.models import Article
from system_settings.models import AgentActivity, AgentRunRecord, WorldAction
from system_settings.sync_state import canonical_hash, record_bulk_change
from ..alchemy_sync import checkpoint_all as checkpoint_alchemy
from ..analytics.archive import enqueue, sealed_days_for
from ..combat.models import CombatFact, CombatIntegrity, Exploration
from ..cooking_sync import checkpoint_all as checkpoint_cooking
from ..farm_gate import guarded_write
from ..farm_models import AgentFarm, FarmOperation
from ..fishing.models import FishingConfig, FishingIntegrity, FishingProfile, FishingTrip
from ..fishing.sync import database_data as fishing_database_data, digest as fishing_digest
from ..life_models import LifeCycle, LifeInterleavingState, LifeItem, LifeRevision
from ..life_sync import checkpoint_all as checkpoint_life
from ..life_time import SHANGHAI, local_time, storage_time
from ..lottery_models import LotteryTicket
from ..market_models import MarketBatch, MarketListing, MarketSession, MarketTransaction
from ..market_plan_models import MarketGoal, MarketPlan
from ..market_sync import refresh_restored_checkpoints as refresh_market_checkpoints
from ..models import WorldLedger
from ..travel_models import AgentInventoryItem
from .ledger_archive import _active_owners, _globally_sealed_days, fold_agent_ledger_rows_in_tx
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


def _farm_protected_refs(owner: str | None = None) -> tuple[set[str], set[str], set[str], set[str], set[str]]:
    """Collect live cross-domain IDs referenced by AgentFarm.state for market, life, and WorldAction sync."""
    tx_ids: set[str] = set()
    session_ids: set[str] = set()
    life_item_ids: set[str] = set()
    plan_ids: set[str] = set()
    automation_action_ids: set[str] = set()

    qs = AgentFarm.objects.all()
    if owner is not None:
        qs = qs.filter(owner_id=owner)
    for state in qs.values_list('state', flat=True):
        if not isinstance(state, dict):
            continue
        for animal in state.get('animals') or []:
            if isinstance(animal, dict) and animal.get('market_trade_id'):
                tx_ids.add(str(animal['market_trade_id']))
        for key in state.get('market_purchase_keys') or []:
            if key:
                tx_ids.add(str(key))
        auto = state.get('automation')
        if isinstance(auto, dict) and auto.get('id'):
            automation_action_ids.add(str(auto['id']))
        for pid, plan in (state.get('planting_plans') or {}).items():
            plan_ids.add(str(pid))
            if not isinstance(plan, dict):
                continue
            if plan.get('item_id'):
                life_item_ids.add(str(plan['item_id']))
            for purchase in plan.get('purchases') or []:
                if isinstance(purchase, dict) and purchase.get('id'):
                    tx_ids.add(str(purchase['id']))
            for version in plan.get('versions') or []:
                origin = version.get('market_source') if isinstance(version, dict) else None
                if isinstance(origin, dict) and origin.get('session_id'):
                    session_ids.add(str(origin['session_id']))
    return tx_ids, session_ids, life_item_ids, plan_ids, automation_action_ids


def _combat_fact_market_refs(owner: str | None = None, *, prefix_cutoffs=None) -> tuple[set[str], set[str]]:
    """Collect MarketTransaction and MarketListing IDs referenced by surviving CombatFact rows."""
    tx_ids: set[str] = set()
    listing_ids: set[str] = set()
    qs = CombatFact.objects.filter(kind__in=('trade', 'gear_trade_in', 'gear_trade_out'))
    if owner is not None:
        qs = qs.filter(owner_id=owner)
    for actor, sequence, payload in qs.values_list('actor_id', 'sequence', 'payload').iterator(chunk_size=1000):
        if prefix_cutoffs and sequence < prefix_cutoffs.get(actor, 0):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get('transaction_id'):
            tx_ids.add(str(payload['transaction_id']))
        if payload.get('listing_id'):
            listing_ids.add(str(payload['listing_id']))
        res = payload.get('result')
        if isinstance(res, dict) and res.get('listing_id'):
            listing_ids.add(str(res['listing_id']))
    return tx_ids, listing_ids


def _fishing_trade_stock_deltas(
    owner_id: str,
    actor_id: str,
    kind: str,
    result: dict,
    fishing_config_owners: set[str],
    fishing_profiles: set[tuple[str, str]],
) -> list[tuple[str, str, str, int]] | None:
    """Return exact fishing/sync.py stock deltas if this fishing trade can fold into FishingIntegrity.archived."""
    sku = str(result.get('fishing_sku') or '')
    if not sku.startswith(('bait.', 'fish.')):
        return []
    if owner_id not in fishing_config_owners:
        return None
    if kind in ('list', 'withdraw'):
        return []
    qty = result.get('quantity', 0)
    if type(qty) is not int or qty < 0:
        return None
    if (owner_id, actor_id) not in fishing_profiles:
        return None
    if kind == 'buy_shop':
        if not sku.startswith('bait.'):
            return None
        return [(owner_id, actor_id, sku, qty)] if qty else []
    if kind == 'sell':
        return [(owner_id, actor_id, sku, -qty)] if qty else []
    if kind == 'buy_listing':
        seller_id = str(result.get('seller_id') or '')
        if not seller_id or (owner_id, seller_id) not in fishing_profiles:
            return None
        return [(owner_id, actor_id, sku, qty), (owner_id, seller_id, sku, -qty)] if qty else []
    return None


def _ensure_fishing_archive_entry(archived_map: dict, owner_id: str, actor_id: str) -> dict:
    entry = archived_map.get(actor_id)
    if isinstance(entry, dict) and 'stock' in entry and 'through' in entry:
        return entry
    entry = {
        'through': ['1970-01-01T00:00:00.000+08:00', ''],
        'source': canonical_hash(['fishing-market-stock-baseline', owner_id, actor_id]),
        'experience': 0,
        'days': {},
        'discoveries': {},
        'recent': [],
        'stock': {},
    }
    archived_map[actor_id] = entry
    return entry


def _refresh_fishing_digests(owners: set[str]) -> None:
    if not owners:
        return
    fish_data = fishing_database_data()
    for oid in sorted(owners):
        if FishingConfig.objects.filter(pk=oid).exists():
            FishingIntegrity.objects.update_or_create(
                pk=oid, defaults={'digest': fishing_digest(fish_data, oid)},
            )


@guarded_write
def archive_market_details(*, owner: str | None = None, retention_days: int = 14,
                           max_rows: int = 20000, dry_run: bool = False, now=None,
                           listing_ids: set[str] | None = None, prefix_cutoffs=None) -> dict:
    """Prune aged closed market transactions, coupled market:* ledgers, sessions, and closed listings safely."""
    if prefix_cutoffs and (not dry_run or listing_ids is None):
        raise ValueError('战斗截断边界仅供指定挂牌的市场归档预览')
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)

    # Collect all cross-domain protected MarketTransaction, MarketListing, and MarketSession IDs.
    protected_tx_ids: set[str] = set()
    protected_listing_ids: set[str] = set()

    farm_tx_ids, farm_session_ids, _, _, _ = _farm_protected_refs(owner)
    protected_tx_ids.update(farm_tx_ids)

    combat_tx_ids, combat_listing_ids = _combat_fact_market_refs(owner, prefix_cutoffs=prefix_cutoffs)
    protected_tx_ids.update(combat_tx_ids)
    protected_listing_ids.update(combat_listing_ids)

    # Identify expired sealed MarketBatches eligible to retire (excluding batches referenced by fishing buy_shop).
    fishing_batch_ids: set[str] = set()
    fish_buy_qs = MarketTransaction.objects.filter(result__has_key='fishing_sku', operation__kind='buy_shop')
    if owner is not None:
        fish_buy_qs = fish_buy_qs.filter(owner_id=owner)
    for op in fish_buy_qs.values_list('operation', flat=True).iterator(chunk_size=1000):
        if isinstance(op, dict) and op.get('batch_id'):
            fishing_batch_ids.add(str(op['batch_id']))

    batch_qs = MarketBatch.objects.all()
    if owner is not None:
        batch_qs = batch_qs.filter(owner_id=owner)
    all_batches = list(batch_qs.values('id', 'owner_id', 'starts_at', 'expires_at', 'purchase_keys'))
    batch_owner_days = [
        (b['owner_id'], local_time(dt).date())
        for b in all_batches
        if b['expires_at'] is not None and b['expires_at'] < cutoff_dt
        for dt in (b['starts_at'], b['expires_at']) if dt is not None
    ]
    sealed_batches = _sealed_owner_days(batch_owner_days, dry_run=dry_run) if listing_ids is None else {}
    retire_batch_pks: list[str] = []
    prune_keys_batch_ids: set[str] = set()
    for b in all_batches:
        bid = str(b['id'])
        is_aged_sealed = (
            listing_ids is None
            and b['expires_at'] is not None
            and b['expires_at'] < cutoff_dt
            and b['starts_at'] is not None
            and local_time(b['starts_at']).date() in sealed_batches.get(b['owner_id'], set())
            and local_time(b['expires_at']).date() in sealed_batches.get(b['owner_id'], set())
        )
        if is_aged_sealed and bid not in fishing_batch_ids and len(retire_batch_pks) < max_rows:
            retire_batch_pks.append(bid)
        elif is_aged_sealed and bid in fishing_batch_ids:
            # Keep the MarketBatch row for fishing/sync.py (`supplies` lookup), but do not pin non-fishing
            # purchase_keys; any retired tx PKs are pruned from `batch.purchase_keys` atomically below.
            prune_keys_batch_ids.add(bid)
        else:
            # Surviving recent/unsealed MarketBatch requires all its purchase_keys to remain (reconcile_market).
            if isinstance(b.get('purchase_keys'), list):
                protected_tx_ids.update(str(k) for k in b['purchase_keys'] if k)

    # AgentInventoryItem.source['market_trade_id'] (reconcile_market._validate_inventory_transfers)
    inv_qs = AgentInventoryItem.objects.filter(source__has_key='market_trade_id')
    if owner is not None:
        inv_qs = inv_qs.filter(owner_id=owner)
    for src in inv_qs.values_list('source', flat=True).iterator(chunk_size=1000):
        if isinstance(src, dict) and src.get('market_trade_id'):
            protected_tx_ids.add(str(src['market_trade_id']))

    # Surviving LifeItem.context['debit_keys'] (reconcile_life)
    life_debit_ids = {
        str(key)
        for context in LifeItem.objects.filter(context__has_key='debit_keys').values_list('context', flat=True).iterator()
        for key in (context.get('debit_keys', []) if isinstance(context, dict) else [])
        if key
    }
    for key in life_debit_ids:
        if key.startswith('market:'):
            parts = key.split(':')
            if len(parts) >= 2 and parts[1]:
                protected_tx_ids.add(parts[1])

    # Load MarketListings to decide coupled closed-listing + listing-transaction retirement.
    all_listings_qs = MarketListing.objects.all()
    if owner is not None:
        all_listings_qs = all_listings_qs.filter(owner_id=owner)
    if listing_ids is not None:
        all_listings_qs = all_listings_qs.filter(pk__in=listing_ids)
    all_listings = list(
        all_listings_qs.values('id', 'owner_id', 'status', 'created_at', 'updated_at', 'operation_keys', 'item')
    )
    listing_by_id = {str(r['id']): r for r in all_listings}

    listing_kinds = ('list', 'list_combat_equipment', 'buy_listing', 'withdraw')
    listing_tx_qs = MarketTransaction.objects.filter(
        operation__kind__in=listing_kinds,
    )
    if owner is not None:
        listing_tx_qs = listing_tx_qs.filter(owner_id=owner)
    if listing_ids is not None:
        scoped_op_keys = [
            str(k) for lrow in all_listings for k in (lrow.get('operation_keys') or []) if k
        ]
        lid_list = list(listing_ids)
        scope_q = Q(operation__listing_id__in=lid_list) | Q(result__listing_id__in=lid_list)
        if scoped_op_keys:
            scope_q |= Q(pk__in=scoped_op_keys)
        listing_tx_qs = listing_tx_qs.filter(scope_q)
    tx_by_listing: dict[str, set[str]] = {}
    listing_tx_meta: dict[str, dict] = {}
    for row in listing_tx_qs.values(
        'id', 'owner_id', 'actor_id', 'created_at', 'session__status', 'operation', 'result',
    ).iterator(chunk_size=2000):
        tid = str(row['id'])
        op = row['operation'] if isinstance(row['operation'], dict) else {}
        res = row['result'] if isinstance(row['result'], dict) else {}
        kind = op.get('kind')
        lid = str((res.get('listing_id') if kind in ('list', 'list_combat_equipment') else op.get('listing_id')) or '')
        if lid:
            tx_by_listing.setdefault(lid, set()).add(tid)
        listing_tx_meta[tid] = {
            'id': tid,
            'owner_id': row['owner_id'],
            'actor_id': row['actor_id'],
            'created_at': row['created_at'],
            'session_status': row['session__status'],
            'kind': kind,
            'quantity': res.get('quantity'),
            'has_fishing': 'fishing_sku' in res,
            'result': res,
            'listing_id': lid,
        }
    for lid, lrow in listing_by_id.items():
        for k in (lrow.get('operation_keys') or []):
            if k:
                tx_by_listing.setdefault(lid, set()).add(str(k))

    # Determine sealed days for listings & listing transactions.
    list_owner_days: list[tuple[str, object]] = []
    for lrow in all_listings:
        if lrow['status'] != 'active' and lrow['updated_at'] and lrow['updated_at'] < cutoff_dt:
            for dt in (lrow['created_at'], lrow['updated_at']):
                if dt is not None:
                    list_owner_days.append((lrow['owner_id'], local_time(dt).date()))
    for meta in listing_tx_meta.values():
        if meta['created_at'] and meta['created_at'] < cutoff_dt:
            list_owner_days.append((meta['owner_id'], local_time(meta['created_at']).date()))
    sealed_listings = _sealed_owner_days(list_owner_days, dry_run=dry_run)

    existing_combat_chains = set(CombatIntegrity.objects.values_list('pk', flat=True))
    fishing_config_owners = set(
        FishingConfig.objects.filter(**({'pk': owner} if owner is not None else {})).values_list('pk', flat=True)
    )
    fishing_profiles = set(
        FishingProfile.objects.filter(**({'owner_id': owner} if owner is not None else {})).values_list('owner_id', 'pk')
    )

    # Identify aged sealed `reprice` transactions (price-edit logs with zero stock/money delta) so they can be
    # trimmed from surviving MarketListing.operation_keys and retired along with their empty aged MarketSessions.
    retire_reprice_pks: list[str] = []
    reprice_fishing_owners: set[str] = set()
    if listing_ids is None:
        reprice_qs = MarketTransaction.objects.filter(
            operation__kind='reprice',
            created_at__lt=cutoff_dt,
        ).exclude(session__status='active')
        if owner is not None:
            reprice_qs = reprice_qs.filter(owner_id=owner)
        reprice_candidates: list[dict] = []
        for row in reprice_qs.order_by('created_at', 'pk').values('id', 'owner_id', 'created_at', 'result').iterator(chunk_size=2000):
            tid = str(row['id'])
            if tid in protected_tx_ids:
                continue
            reprice_candidates.append(row)
            if len(reprice_candidates) >= max_rows:
                break
        sealed_reprices = _sealed_owner_days(
            [(r['owner_id'], local_time(r['created_at']).date()) for r in reprice_candidates], dry_run=dry_run,
        )
        for row in reprice_candidates:
            if local_time(row['created_at']).date() in sealed_reprices.get(row['owner_id'], set()):
                retire_reprice_pks.append(row['id'])
                res = row['result'] if isinstance(row['result'], dict) else {}
                if res.get('fishing_sku'):
                    reprice_fishing_owners.add(row['owner_id'])
    retire_reprice_set = {str(pk) for pk in retire_reprice_pks}

    retire_listing_pks: list[str] = []
    retire_listing_tx_pks: list[str] = []
    combat_material_deltas: dict[str, Counter] = {}
    fishing_stock_deltas: dict[tuple[str, str], Counter] = {}
    fishing_touched_owners: set[str] = set(reprice_fishing_owners)
    budgeted_tx_ids = set(retire_reprice_set)
    budget_left = max(0, max(1, int(max_rows)) - len(budgeted_tx_ids))

    for lid, lrow in sorted(listing_by_id.items(), key=lambda kv: (kv[1]['updated_at'] or cutoff_dt, kv[0])):
        sku = str(((lrow.get('item') or {}).get('source') or {}).get('sku') or '')
        is_fish_listing = sku.startswith('fish.')
        is_candidate = (
            lrow['status'] != 'active'
            and lrow['updated_at'] is not None
            and lrow['updated_at'] < cutoff_dt
            and lid not in protected_listing_ids
            and (not is_fish_listing or (listing_ids is None and lrow['owner_id'] in fishing_config_owners))
            and lrow['created_at'] is not None
            and local_time(lrow['created_at']).date() in sealed_listings.get(lrow['owner_id'], set())
            and local_time(lrow['updated_at']).date() in sealed_listings.get(lrow['owner_id'], set())
        )
        linked_txs = sorted(tx_by_listing.get(lid, set()))
        if not is_candidate:
            protected_tx_ids.update(tid for tid in linked_txs if tid not in retire_reprice_set)
            continue

        # Every linked MarketTransaction must also be eligible to retire atomically with the listing.
        can_retire_group = True
        group_deltas: list[tuple[str, str, int]] = []
        group_fishing_deltas: list[tuple[str, str, str, int]] = []
        group_touches_fishing = is_fish_listing
        for tid in linked_txs:
            if tid in protected_tx_ids:
                can_retire_group = False
                break
            meta = listing_tx_meta.get(tid)
            if meta is None:
                # Transaction already gone or non-listing kind in operation_keys; fetch check via protection.
                continue
            if (meta['session_status'] == 'active'
                    or not meta['created_at']
                    or meta['created_at'] >= cutoff_dt
                    or local_time(meta['created_at']).date() not in sealed_listings.get(meta['owner_id'], set())):
                can_retire_group = False
                break
            if meta['has_fishing']:
                if listing_ids is not None:
                    can_retire_group = False
                    break
                fdeltas = _fishing_trade_stock_deltas(
                    meta['owner_id'], meta['actor_id'], str(meta['kind'] or ''), meta['result'],
                    fishing_config_owners, fishing_profiles,
                )
                if fdeltas is None:
                    can_retire_group = False
                    break
                group_fishing_deltas.extend(fdeltas)
                group_touches_fishing = True
            if sku.startswith('combat.material.') and meta['kind'] in ('list', 'buy_listing', 'withdraw'):
                qty = meta['quantity']
                if meta['actor_id'] not in existing_combat_chains or type(qty) is not int or qty < 1:
                    can_retire_group = False
                    break
                delta = -qty if meta['kind'] == 'list' else qty
                group_deltas.append((meta['actor_id'], sku, delta))

        new_tx_ids = set(linked_txs) - budgeted_tx_ids
        if can_retire_group and len(new_tx_ids) <= budget_left:
            retire_listing_pks.append(lid)
            retire_listing_tx_pks.extend(linked_txs)
            budgeted_tx_ids.update(new_tx_ids)
            budget_left -= len(new_tx_ids)
            for actor_id, mat_sku, delta in group_deltas:
                combat_material_deltas.setdefault(actor_id, Counter())[mat_sku] += delta
            for oid, actor_id, fsku, delta in group_fishing_deltas:
                fishing_stock_deltas.setdefault((oid, actor_id), Counter())[fsku] += delta
            if group_touches_fishing:
                fishing_touched_owners.add(lrow['owner_id'])
        else:
            protected_tx_ids.update(tid for tid in linked_txs if tid not in retire_reprice_set)

    # Protect listing-kind txs ONLY when their MarketListing still survives; orphan txs whose listing was already
    # pruned (e.g. pre-v1.7.6) are eligible to retire and heal stock_validation.py.
    retire_listing_set = set(retire_listing_pks)
    orphan_listing_tx_pks: list[str] = []
    for tid, meta in listing_tx_meta.items():
        lid = meta['listing_id']
        if lid and lid in listing_by_id:
            if lid not in retire_listing_set:
                protected_tx_ids.add(tid)
        elif (listing_ids is None and budget_left > 0
              and tid not in protected_tx_ids
              and meta['session_status'] != 'active'
              and not meta['has_fishing']
              and meta['created_at'] is not None
              and meta['created_at'] < cutoff_dt
              and local_time(meta['created_at']).date() in sealed_listings.get(meta['owner_id'], set())):
            orphan_listing_tx_pks.append(tid)
            budget_left -= 1

    # Collect non-listing aged sealed MarketTransaction rows (including foldable fishing buy_shop/sell trades).
    retire_listing_tx_set = set(retire_listing_tx_pks) | set(orphan_listing_tx_pks) | retire_reprice_set
    other_tx_pks: list[str] = []
    if budget_left > 0 and listing_ids is None:
        tx_qs = (
            MarketTransaction.objects.filter(created_at__lt=cutoff_dt)
            .exclude(session__status='active')
            .exclude(Q(operation__has_key='kind') & Q(operation__kind__in=(*listing_kinds, 'reprice')))
        )
        if owner is not None:
            tx_qs = tx_qs.filter(owner_id=owner)
        # Stream past protected rows so an old protected prefix cannot stall unprotected pruning.
        tx_candidates: list[dict] = []
        tx_fish_deltas_by_id: dict[str, list[tuple[str, str, str, int]]] = {}
        for row in tx_qs.order_by('created_at', 'pk').values(
            'id', 'owner_id', 'actor_id', 'created_at', 'operation', 'result',
        ).iterator(chunk_size=2000):
            tid = str(row['id'])
            if tid in protected_tx_ids or tid in retire_listing_tx_set:
                continue
            res = row['result'] if isinstance(row['result'], dict) else {}
            if 'fishing_sku' in res:
                op = row['operation'] if isinstance(row['operation'], dict) else {}
                fdeltas = _fishing_trade_stock_deltas(
                    row['owner_id'], row['actor_id'], str(op.get('kind') or ''), res,
                    fishing_config_owners, fishing_profiles,
                )
                if fdeltas is None:
                    continue
                tx_fish_deltas_by_id[tid] = fdeltas
            tx_candidates.append(row)
            if len(tx_candidates) >= budget_left:
                break
        sealed_tx = _sealed_owner_days(
            [(r['owner_id'], local_time(r['created_at']).date()) for r in tx_candidates], dry_run=dry_run,
        )
        for r in tx_candidates:
            if local_time(r['created_at']).date() in sealed_tx.get(r['owner_id'], set()):
                tid = str(r['id'])
                other_tx_pks.append(r['id'])
                if tid in tx_fish_deltas_by_id:
                    for oid, actor_id, fsku, delta in tx_fish_deltas_by_id[tid]:
                        fishing_stock_deltas.setdefault((oid, actor_id), Counter())[fsku] += delta
                    fishing_touched_owners.add(r['owner_id'])

    # Deduplicate while preserving deterministic order.
    tx_pks = list(dict.fromkeys([*retire_listing_tx_pks, *orphan_listing_tx_pks, *retire_reprice_pks, *other_tx_pks]))

    # Collect aged sealed MarketPlan & MarketGoal rows (daily plans older than cutoff_day).
    retire_plan_pks: list[str] = []
    retire_goal_pks: list[str] = []
    if listing_ids is None:
        plan_qs = MarketPlan.objects.filter(plan_date__lt=cutoff_day)
        if owner is not None:
            plan_qs = plan_qs.filter(owner_id=owner)
        plan_candidates = list(plan_qs.order_by('plan_date', 'pk').values('id', 'owner_id', 'plan_date')[:max_rows])
        sealed_plans = _sealed_owner_days(
            [(r['owner_id'], r['plan_date']) for r in plan_candidates], dry_run=dry_run,
        )
        retire_plan_pks = [
            r['id'] for r in plan_candidates
            if r['plan_date'] in sealed_plans.get(r['owner_id'], set())
        ]
        if retire_plan_pks:
            retire_goal_pks = list(
                MarketGoal.objects.filter(plan_id__in=retire_plan_pks).values_list('id', flat=True)
            )
    # Ensure we only count actually-existing MarketTransaction rows.
    if retire_listing_tx_pks:
        existing_tx_set = set()
        for start in range(0, len(tx_pks), 2000):
            existing_tx_set.update(
                MarketTransaction.objects.filter(pk__in=tx_pks[start:start + 2000]).values_list('id', flat=True)
            )
        tx_pks = [pk for pk in tx_pks if pk in existing_tx_set]

    # Collect coupled market:* WorldLedger entries for these retiring transactions.
    coupled_ledgers_by_agent: dict[str, list[str]] = {}
    coupled_ledger_count = 0
    if tx_pks:
        for start in range(0, len(tx_pks), 2000):
            chunk = tx_pks[start:start + 2000]
            for lid, aid in (
                WorldLedger.objects.exclude(kind='opening')
                .filter(snapshot__market_transaction_id__in=chunk)
                .values_list('id', 'agent_id')
            ):
                if str(lid) in life_debit_ids:
                    continue
                coupled_ledgers_by_agent.setdefault(aid, []).append(lid)
                coupled_ledger_count += 1

    if dry_run:
        if listing_ids is not None:
            return {'listing_ids': retire_listing_pks}
        tx_pk_set = set(tx_pks)
        sess_qs = (
            MarketSession.objects.exclude(status='active')
            .filter(created_at__lt=cutoff_dt)
            .exclude(pk__in=farm_session_ids)
        )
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
            'ledgers_folded': coupled_ledger_count,
            'sessions_deleted': sess_count,
            'listings_deleted': len(retire_listing_pks),
            'batches_deleted': len(retire_batch_pks),
            'plans_deleted': len(retire_plan_pks),
            'goals_deleted': len(retire_goal_pks),
            'cutoff_day': cutoff_day.isoformat(),
        }

    with transaction.atomic():
        # 1. Fold combat.material.* deltas from retiring listing trades into CombatIntegrity.archive_stock.
        if combat_material_deltas:
            for actor_id in sorted(combat_material_deltas):
                chain = CombatIntegrity.objects.select_for_update().filter(pk=actor_id).first()
                if chain is None:
                    continue
                stock = Counter(chain.archive_stock or {})
                for mat_sku, delta in combat_material_deltas[actor_id].items():
                    stock[mat_sku] += delta
                chain.archive_stock = dict(sorted((k, v) for k, v in stock.items() if v))
                chain.save(update_fields=['archive_stock'])

        # 1b. Fold retired fishing market trade stock deltas into FishingIntegrity.archived[actor]['stock'].
        if fishing_stock_deltas:
            for oid in sorted({o for o, _ in fishing_stock_deltas}):
                integrity, _ = FishingIntegrity.objects.select_for_update().get_or_create(pk=oid)
                archived_map = deepcopy(integrity.archived) if isinstance(integrity.archived, dict) else {}
                for (o, actor_id), sku_deltas in sorted(fishing_stock_deltas.items()):
                    if o != oid:
                        continue
                    entry = _ensure_fishing_archive_entry(archived_map, oid, actor_id)
                    stock = Counter(entry.get('stock') or {})
                    for fsku, delta in sku_deltas.items():
                        stock[fsku] += delta
                    entry['stock'] = dict(sorted((k, v) for k, v in stock.items() if v))
                integrity.archived = archived_map
                integrity.save(update_fields=['archived'])

        # 2. Fold coupled market:* WorldLedger entries with strict balance invariance.
        ledgers_folded = 0
        for aid, ledger_pks in sorted(coupled_ledgers_by_agent.items()):
            ledgers_folded += fold_agent_ledger_rows_in_tx(aid, ledger_pks, cutoff_dt)

        # 3. Trim retired reprice keys from surviving listings, then delete retiring Market rows.
        listings_trimmed = 0
        if retire_reprice_set:
            surviving_listing_ids = [
                lid for lid, lrow in listing_by_id.items()
                if lid not in retire_listing_set
                and any(str(k) in retire_reprice_set for k in (lrow.get('operation_keys') or ()))
            ]
            if surviving_listing_ids:
                to_trim = list(MarketListing.objects.filter(pk__in=surviving_listing_ids))
                updated_listings = []
                for listing in to_trim:
                    keys = listing.operation_keys if isinstance(listing.operation_keys, list) else []
                    trimmed = [k for k in keys if str(k) not in retire_reprice_set]
                    if len(trimmed) != len(keys):
                        listing.operation_keys = trimmed
                        updated_listings.append(listing)
                if updated_listings:
                    MarketListing.objects.bulk_update(updated_listings, ['operation_keys'], batch_size=500)
                    record_bulk_change(MarketListing.objects.filter(pk__in=[row.pk for row in updated_listings]))
                    listings_trimmed = len(updated_listings)

        batch_deleted = delete_with_sync_state(MarketBatch, retire_batch_pks, cold_domain='market')
        tx_deleted = delete_with_sync_state(MarketTransaction, tx_pks, cold_domain='market')
        listing_deleted = delete_with_sync_state(MarketListing, retire_listing_pks, cold_domain='market')
        goal_deleted = delete_with_sync_state(MarketGoal, retire_goal_pks, cold_domain='market')
        plan_deleted = delete_with_sync_state(MarketPlan, retire_plan_pks, cold_domain='market')

        # 3b. Any expired sealed batch no longer referenced by a surviving fishing buy_shop tx can now retire too;
        # surviving fishing-referenced aged batches have retired/missing purchase_keys trimmed.
        batches_trimmed = 0
        if prune_keys_batch_ids:
            still_fish_batches: set[str] = set()
            rem_fish_qs = MarketTransaction.objects.filter(result__has_key='fishing_sku', operation__kind='buy_shop')
            if owner is not None:
                rem_fish_qs = rem_fish_qs.filter(owner_id=owner)
            for op in rem_fish_qs.values_list('operation', flat=True).iterator(chunk_size=1000):
                if isinstance(op, dict) and op.get('batch_id'):
                    still_fish_batches.add(str(op['batch_id']))
            unlocked_batches = sorted(prune_keys_batch_ids - still_fish_batches)
            if unlocked_batches:
                batch_deleted += delete_with_sync_state(MarketBatch, unlocked_batches, cold_domain='market')
            keep_trim_ids = prune_keys_batch_ids & still_fish_batches
            surviving_batches = list(MarketBatch.objects.filter(pk__in=keep_trim_ids)) if keep_trim_ids else []
            referenced_keys = sorted({
                str(k) for b in surviving_batches if isinstance(b.purchase_keys, list)
                for k in b.purchase_keys if k
            })
            live_tx_keys: set[str] = set()
            for start in range(0, len(referenced_keys), 2000):
                live_tx_keys.update(
                    MarketTransaction.objects.filter(pk__in=referenced_keys[start:start + 2000]).values_list('pk', flat=True)
                )
            now_ts = timezone.now()
            updated_batches = []
            for batch in surviving_batches:
                keys = batch.purchase_keys if isinstance(batch.purchase_keys, list) else []
                trimmed = [k for k in keys if str(k) in live_tx_keys]
                if len(trimmed) != len(keys):
                    batch.purchase_keys = trimmed
                    batch.updated_at = now_ts
                    updated_batches.append(batch)
            if updated_batches:
                MarketBatch.objects.bulk_update(updated_batches, ['purchase_keys', 'updated_at'], batch_size=500)
                record_bulk_change(MarketBatch.objects.filter(pk__in=[b.pk for b in updated_batches]))
                batches_trimmed = len(updated_batches)

        # 4. Delete empty closed aged sealed MarketSession rows (PROTECT FK cleared above).
        has_tx = MarketTransaction.objects.filter(session_id=OuterRef('pk'))
        sess_qs = (
            MarketSession.objects.exclude(status='active')
            .filter(created_at__lt=cutoff_dt)
            .exclude(pk__in=farm_session_ids)
            .annotate(_has_tx=Exists(has_tx))
            .filter(_has_tx=False)
        )
        if owner is not None:
            sess_qs = sess_qs.filter(owner_id=owner)
        sess_candidates = (list(sess_qs.order_by('created_at', 'pk').values('id', 'owner_id', 'created_at')[:max_rows])
                           if listing_ids is None else [])
        sealed_sess = _sealed_owner_days(
            [(r['owner_id'], local_time(r['created_at']).date()) for r in sess_candidates], dry_run=False,
        )
        sess_pks = [
            r['id'] for r in sess_candidates
            if local_time(r['created_at']).date() in sealed_sess.get(r['owner_id'], set())
        ]
        sess_deleted = delete_with_sync_state(MarketSession, sess_pks, cold_domain='market')

        # 5. Refresh integrity checkpoints ONCE after batch deletion inside suspend_tracking().
        if tx_deleted or listing_deleted or sess_deleted or batch_deleted or plan_deleted or goal_deleted or batches_trimmed or listings_trimmed:
            refresh_market_checkpoints()
            checkpoint_cooking()
            checkpoint_alchemy()
        if fishing_touched_owners:
            _refresh_fishing_digests(fishing_touched_owners)

    return {
        'transactions_deleted': tx_deleted,
        'ledgers_folded': ledgers_folded,
        'sessions_deleted': sess_deleted,
        'listings_deleted': listing_deleted,
        'batches_deleted': batch_deleted,
        'plans_deleted': plan_deleted,
        'goals_deleted': goal_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }


def _prunable_farm_plans(state: dict, cutoff_day, sealed: set) -> set[str]:
    """Identify aged terminal sealed planting_plans that are no longer referenced by growing plots."""
    if not isinstance(state, dict):
        return set()
    plans = state.get('planting_plans')
    if not isinstance(plans, dict) or not plans:
        return set()
    current_pid = str(state.get('planting_plan_id') or '')
    plot_plan_ids: set[str] = set()
    for plot in state.get('plots') or []:
        crop = plot.get('crop') if isinstance(plot, dict) else None
        origin = crop.get('planting_origin') if isinstance(crop, dict) else None
        if isinstance(origin, dict) and origin.get('plan_id'):
            plot_plan_ids.add(str(origin['plan_id']))

    cutoff_iso = cutoff_day.isoformat()
    prunable: set[str] = set()
    for pid, plan in plans.items():
        if str(pid) == current_pid or str(pid) in plot_plan_ids or not isinstance(plan, dict):
            continue
        if plan.get('status') not in ('completed', 'expired', 'cancelled'):
            continue
        day_str = str(plan.get('day') or '')
        if not day_str or day_str >= cutoff_iso:
            continue
        try:
            plan_day = datetime.fromisoformat(day_str).date()
        except ValueError:
            continue
        if plan_day in sealed:
            prunable.add(str(pid))
    return prunable


def _compute_farm_prefix_cut(state: dict, ops_by_id: dict, surviving_plan_ids: set[str],
                             cutoff_dt, sealed: set, max_rows: int,
                             protected_operations: set[str]) -> tuple[int, int, dict[str, str]]:
    """Find the longest strict prefix of operation_keys that preserves validate_chain and validate_bonus_chain."""
    keys = state.get('operation_keys') or []
    if not isinstance(keys, list) or not keys:
        return 0, int(state.get('archive_planting_experience', 0) or 0), dict(state.get('archive_yield_remainders') or {})

    auto = state.get('automation')
    auto_plan_id = str(auto['id']) if isinstance(auto, dict) and auto.get('id') else ''

    experience = int(state.get('archive_planting_experience', 0) or 0)
    remainders: dict[str, str] = {
        str(k): str(v) for k, v in (state.get('archive_yield_remainders') or {}).items()
        if Decimal(str(v))
    }
    open_cycles: set[str] = set()

    best_cut = 0
    best_exp = experience
    best_rem = dict(remainders)

    limit = min(len(keys), max(1, int(max_rows)))
    for idx in range(limit):
        op_id = str(keys[idx])
        op = ops_by_id.get(op_id)
        if op is None or op_id in protected_operations:
            break
        if op['created_at'] is None or op['created_at'] >= cutoff_dt:
            break
        if local_time(op['created_at']).date() not in sealed:
            break

        operation = op['operation'] if isinstance(op['operation'], dict) else {}
        result = op['result'] if isinstance(op['result'], dict) else {}

        # Never retire an operation still referenced by a surviving planting_plan or legacy automation plan.
        if ((result.get('planting_plan_id') and str(result['planting_plan_id']) in surviving_plan_ids)
                or (result.get('investment_plan_id') and str(result['investment_plan_id']) in surviving_plan_ids)
                or (auto_plan_id and str(result.get('automatic_plan_id') or '') == auto_plan_id)):
            break

        kind = operation.get('kind')
        if kind == 'plant':
            for crop in result.get('cycles') or []:
                if isinstance(crop, dict) and crop.get('cycle_id'):
                    open_cycles.add(str(crop['cycle_id']))
        elif kind == 'harvest' and 'harvested' in result:
            for harvested in result.get('harvested') or []:
                crop = harvested.get('crop') if isinstance(harvested, dict) else None
                if isinstance(crop, dict) and crop.get('quality_version') == 1 and crop.get('cycle_id'):
                    open_cycles.discard(str(crop['cycle_id']))
            exp_after = result.get('experience_after')
            if type(exp_after) is int and exp_after >= experience:
                experience = exp_after

        for entry in result.get('production_bonus') or []:
            if isinstance(entry, dict) and entry.get('sku') and 'remainder_after' in entry:
                after = Decimal(str(entry['remainder_after']))
                if after:
                    remainders[str(entry['sku'])] = str(after)
                else:
                    remainders.pop(str(entry['sku']), None)

        # Safe prefix boundary: zero open planted cycles crossing the cut.
        if not open_cycles:
            best_cut = idx + 1
            best_exp = experience
            best_rem = dict(remainders)

    return best_cut, best_exp, best_rem


@guarded_write
def archive_farm_operations(*, owner: str | None = None, retention_days: int = 14,
                            max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged terminal planting_plans and prefix-archive sealed FarmOperation rows with chain baselines."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    farms_qs = AgentFarm.objects.order_by('pk')
    if owner is not None:
        farms_qs = farms_qs.filter(owner_id=owner)
    protected_by_actor: dict[str, set[str]] = {}
    charges = LifeItem.objects.filter(actor_id__in=farms_qs.order_by().values('pk'), context__has_key='debit_keys')
    for actor, context in charges.values_list('actor_id', 'context').iterator(chunk_size=1000):
        keys = context.get('debit_keys') if isinstance(context, dict) else None
        if isinstance(keys, list):
            protected_by_actor.setdefault(actor, set()).update(
                key.removeprefix('farm:') for key in keys if isinstance(key, str) and key.startswith('farm:')
            )
    farms = list(farms_qs)

    total_deleted = 0
    total_ledgers_folded = 0
    total_plans_pruned = 0
    remaining = max(1, int(max_rows))
    any_farm_updated = False

    for farm in farms:
        if remaining <= 0:
            break
        state = farm.state if isinstance(farm.state, dict) else {}
        protected_operations = protected_by_actor.get(farm.pk, set())
        keys = state.get('operation_keys') or []
        plans = state.get('planting_plans') or {}

        ops_rows = list(
            FarmOperation.objects.filter(farm=farm)
            .values('id', 'created_at', 'operation', 'result')
        )
        ops_by_id = {str(r['id']): r for r in ops_rows}
        key_set = {str(k) for k in keys}
        orphan_ops = [
            r for r in ops_rows
            if str(r['id']) not in key_set and str(r['id']) not in protected_operations
            and r['created_at'] is not None and r['created_at'] < cutoff_dt
        ]

        days = {local_time(r['created_at']).date() for r in ops_rows if r['created_at'] is not None}
        for plan in plans.values():
            if isinstance(plan, dict) and plan.get('day'):
                try:
                    days.add(datetime.fromisoformat(str(plan['day'])).date())
                except ValueError:
                    pass
        sealed = sealed_days_for(farm.owner_id, days)
        missing = {d for d in days if d < cutoff_day and d not in sealed}
        if missing and not dry_run:
            enqueue(farm.owner_id, sorted(missing))

        prunable_plans = _prunable_farm_plans(state, cutoff_day, sealed)
        surviving_plan_ids = {str(pid) for pid in plans if str(pid) not in prunable_plans}
        cut, exp_at_cut, rem_at_cut = _compute_farm_prefix_cut(
            state, ops_by_id, surviving_plan_ids, cutoff_dt, sealed, remaining, protected_operations,
        )
        retire_prefix_pks = [str(k) for k in keys[:cut]]
        orphan_pks = [
            str(r['id']) for r in orphan_ops
            if local_time(r['created_at']).date() in sealed
        ][:max(0, remaining - len(retire_prefix_pks))]
        retire_all_pks = list(dict.fromkeys([*retire_prefix_pks, *orphan_pks]))

        if not prunable_plans and not retire_all_pks:
            continue

        if dry_run:
            total_plans_pruned += len(prunable_plans)
            total_deleted += len(retire_all_pks)
            if retire_all_pks:
                total_ledgers_folded += (
                    WorldLedger.objects.filter(pk__in=[f'farm:{pk}' for pk in retire_all_pks], agent_id=farm.pk)
                    .exclude(kind='opening').count()
                )
            remaining -= len(retire_all_pks)
            continue

        with transaction.atomic():
            locked_farm = AgentFarm.objects.select_for_update().get(pk=farm.pk)
            locked_state = dict(locked_farm.state) if isinstance(locked_farm.state, dict) else {}
            locked_keys = list(locked_state.get('operation_keys') or [])
            # Verify prefix did not change concurrently before modifying state.
            if cut > 0 and [str(k) for k in locked_keys[:cut]] != retire_prefix_pks:
                continue

            folded = fold_agent_ledger_rows_in_tx(
                locked_farm.pk, [f'farm:{pk}' for pk in retire_all_pks], cutoff_dt,
            ) if retire_all_pks else 0

            state_changed = False
            if prunable_plans and isinstance(locked_state.get('planting_plans'), dict):
                new_plans = {
                    pid: p for pid, p in locked_state['planting_plans'].items()
                    if str(pid) not in prunable_plans
                }
                if len(new_plans) != len(locked_state['planting_plans']):
                    total_plans_pruned += len(locked_state['planting_plans']) - len(new_plans)
                    locked_state['planting_plans'] = new_plans
                    state_changed = True

            if cut > 0:
                retire_prefix_set = set(retire_prefix_pks)
                locked_state['operation_keys'] = locked_keys[cut:]
                if 'yield_bonus_keys' in locked_state and isinstance(locked_state['yield_bonus_keys'], list):
                    locked_state['yield_bonus_keys'] = [
                        k for k in locked_state['yield_bonus_keys'] if str(k) not in retire_prefix_set
                    ]
                if exp_at_cut > 0 or 'archive_planting_experience' in locked_state:
                    locked_state['archive_planting_experience'] = exp_at_cut
                if rem_at_cut:
                    locked_state['archive_yield_remainders'] = rem_at_cut
                else:
                    locked_state.pop('archive_yield_remainders', None)
                state_changed = True

            if state_changed:
                locked_farm.state = locked_state
                locked_farm.save(update_fields=['state'])
                any_farm_updated = True

            deleted = delete_with_sync_state(FarmOperation, retire_all_pks, cold_domain='farm') if retire_all_pks else 0
            total_deleted += deleted
            total_ledgers_folded += folded
            remaining -= deleted

    if any_farm_updated and not dry_run:
        with transaction.atomic():
            refresh_market_checkpoints()

    return {
        'farm_operations_deleted': total_deleted,
        'planting_plans_pruned': total_plans_pruned,
        'ledgers_folded': total_ledgers_folded,
        'cutoff_day': cutoff_day.isoformat(),
    }


@guarded_write
def archive_life_details(*, owner: str | None = None, retention_days: int = 14,
                         max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Prune aged terminal LifeItem rows, their LifeRevision diffs, and unreferenced LifeCycle rows."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    protected_item_ids = set(
        LifeInterleavingState.objects.exclude(item_id__isnull=True).values_list('item_id', flat=True)
    )
    _, _, farm_life_ids, _, _ = _farm_protected_refs(owner)
    protected_item_ids.update(farm_life_ids)

    # Protect LifeItems referenced by blacksmith WorldActions (blacksmith_sync.py:371).
    for snap in WorldAction.objects.filter(snapshot__has_key='blacksmith').values_list('snapshot', flat=True):
        if isinstance(snap, dict) and snap.get('life_item_id'):
            protected_item_ids.add(str(snap['life_item_id']))

    item_qs = (
        LifeItem.objects.filter(
            status__in=('completed', 'rest', 'done', 'skipped', 'cancelled', 'failed'),
            scheduled_at__lt=cutoff_dt,
        )
        .exclude(pk__in=protected_item_ids)
        .exclude(context__has_key='adventure_reservation_id')
        .filter(
            ~Exists(LotteryTicket.objects.filter(life_item_id=OuterRef('pk'))),
            ~Exists(FishingTrip.objects.filter(life_item_id=OuterRef('pk'))),
        )
    )
    if owner is not None:
        item_qs = item_qs.filter(owner_id=owner)
    item_rows = list(item_qs.order_by('scheduled_at', 'pk').values('id', 'owner_id', 'activity')[:max_rows])
    item_pks = [r['id'] for r in item_rows]
    fishing_life_owners = {r['owner_id'] for r in item_rows if r['activity'] == 'fishing' and r['owner_id']}
    item_rev_pks = list(LifeRevision.objects.filter(item_id__in=item_pks).values_list('id', flat=True)) if item_pks else []
    # Also prune aged LifeRevision schedule-diff logs on retained terminal LifeItems (e.g. lottery/reservation provenance).
    aged_rev_qs = LifeRevision.objects.filter(
        created_at__lt=cutoff_dt,
        item__status__in=('completed', 'rest', 'done', 'skipped', 'cancelled', 'failed'),
    )
    if owner is not None:
        aged_rev_qs = aged_rev_qs.filter(item__owner_id=owner)
    aged_rev_pks = list(aged_rev_qs.order_by('created_at', 'pk').values_list('id', flat=True)[:max_rows])
    rev_pks = list(dict.fromkeys([*item_rev_pks, *aged_rev_pks]))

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
        revs_deleted = delete_with_sync_state(LifeRevision, rev_pks, cold_domain='life')
        items_deleted = delete_with_sync_state(LifeItem, item_pks, cold_domain='life')
        has_live_item = LifeItem.objects.filter(cycle_id=OuterRef('pk'))
        cycle_qs = LifeCycle.objects.filter(ends_at__lt=cutoff_dt).annotate(_used=Exists(has_live_item)).filter(_used=False)
        if owner is not None:
            cycle_qs = cycle_qs.filter(owner_id=owner)
        cycle_pks = list(cycle_qs.order_by('ends_at', 'pk').values_list('id', flat=True)[:max_rows])
        cycles_deleted = delete_with_sync_state(LifeCycle, cycle_pks, cold_domain='life')
        if revs_deleted or items_deleted or cycles_deleted:
            checkpoint_life()
        if fishing_life_owners:
            _refresh_fishing_digests(fishing_life_owners)

    return {
        'life_items_deleted': items_deleted,
        'life_revisions_deleted': revs_deleted,
        'life_cycles_deleted': cycles_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }


@guarded_write
def archive_world_actions(*, owner: str | None = None, retention_days: int = 7, max_rows: int = 20000,
                          dry_run: bool = False, now=None) -> dict:
    """Prune aged completed WorldAction rows while preserving all cross-domain integrity evidence."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    _, _, _, surviving_plan_ids, automation_action_ids = _farm_protected_refs(owner)

    # Protect WorldActions referenced by surviving CombatFact consumption payloads (frozen_validation.py).
    protected_action_ids: set[str] = set(automation_action_ids)
    cf_qs = CombatFact.objects.filter(payload__has_key='consumption')
    if owner is not None:
        cf_qs = cf_qs.filter(owner_id=owner)
    for payload in cf_qs.values_list('payload', flat=True).iterator(chunk_size=1000):
        if isinstance(payload, dict):
            for entry in payload.get('consumption') or []:
                if isinstance(entry, dict) and entry.get('action_id'):
                    protected_action_ids.add(str(entry['action_id']))

    # Protect WorldActions retained as provenance for surviving planting_plans or agentless LifeItem records.
    if surviving_plan_ids:
        protected_action_ids.update(
            WorldAction.objects.filter(
                snapshot__has_key='planting_plan_id',
                snapshot__planting_plan_id__in=surviving_plan_ids,
            ).values_list('id', flat=True)
        )
    life_record_ids = set(
        LifeItem.objects.exclude(record_id='').values_list('record_id', flat=True)
    )
    if life_record_ids:
        agentless_record_ids = set(
            AgentRunRecord.objects.filter(pk__in=life_record_ids, agent_id__isnull=True)
            .values_list('pk', flat=True)
        )
        if agentless_record_ids:
            protected_action_ids.update(
                WorldAction.objects.filter(record_id__in=agentless_record_ids).values_list('id', flat=True)
            )
    published_post = Article.objects.filter(
        pk=OuterRef('published_post_id'), author=OuterRef('published_post_owner'),
    ).exclude(agent_post_creator_id='')

    qs = (
        WorldAction.objects.filter(
            status__in=('success', 'failed', 'skipped'),
            effects_done=True,
            created_at__lt=cutoff_dt,
        )
        .filter(Q(consumed_at__isnull=True) | Q(consumed_at__lt=cutoff_dt))
        .exclude(pk__in=protected_action_ids)
        .exclude(snapshot__has_key='photo')
        .exclude(snapshot__contains={'notification_pending': True})
        .exclude(snapshot__has_key='blacksmith')
        .exclude(snapshot__has_key='blacksmith_energy')
        .exclude(snapshot__has_key='cooking')
        .exclude(snapshot__has_key='cooking_energy')
        .exclude(snapshot__has_key='alchemy')
        .exclude(snapshot__has_key='alchemy_energy')
        .alias(
            fishing_trip_id=KT('result__fishing_trip_id'),
            market_session_id=KT('result__session_id'),
            published_post_id=KT('result__post_id'),
            published_post_owner=KT('snapshot__config__owner_id'),
        )
        .exclude(
            Q(status='success', snapshot__draft__has_key='source_urls', snapshot__has_key='materials')
            & Exists(published_post)
        )
        .filter(
            ~Exists(FishingTrip.objects.filter(pk=OuterRef('fishing_trip_id'))),
            ~Exists(MarketSession.objects.filter(pk=OuterRef('market_session_id'))),
        )
        .exclude(result__has_key='fishing_event_id', result__fishing_trip_id__isnull=True)
    )
    if owner is not None:
        qs = qs.filter(snapshot__owner_id=owner)
    pks = list(qs.order_by('created_at', 'pk').values_list('id', flat=True)[:max_rows])
    if dry_run:
        return {'world_actions_deleted': len(pks), 'cutoff_day': cutoff_day.isoformat()}
    with transaction.atomic():
        deleted = delete_with_sync_state(WorldAction, pks, cold_domain='world_action')
    return {'world_actions_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}


@guarded_write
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
        deleted = delete_with_sync_state(AgentRunRecord, pks, cold_domain='run_record')
    return {'run_records_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}


@guarded_write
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
        deleted = delete_with_sync_state(AgentActivity, pks, cold_domain='activity')
    return {'work_activities_deleted': deleted, 'cutoff_day': cutoff_day.isoformat()}

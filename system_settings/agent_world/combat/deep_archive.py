"""Deep battle-count-based combat archiving with lossless discovery persistence and strict sync invariants."""
from collections import Counter
from datetime import datetime, time, timedelta
import logging
from django.db import transaction
from django.db.models import Max, Min
from django.db.models.fields.json import KT
from django.utils import timezone

from utils.sync_policy import SyncError

from ..analytics.archive import DEFAULT_SEAL_CUTOFF_DAYS, enqueue, sealed_days_for
from ..farm_gate import guarded_write
from ..life_models import LifeInterleavingState, LifeItem, LifeRevision
from ..life_sync import checkpoint_all as checkpoint_life
from ..life_time import SHANGHAI, local_time, storage_time
from ..maintenance.policy import DEFAULT_COMBAT_KEEP_BATTLES
from ..maintenance.detail_archive import archive_market_details
from ..maintenance.sync_state_prune import delete_with_sync_state
from ..market_models import MarketListing
from .analytics_models import (
    CombatPartyCoverage,
    CombatPartyDay,
    CombatPartySettlement,
    CombatSoloSettlement,
)
from .archive import _inventory_stock, append_checkpoint, checkpoint_before_battle
from .archive_days import build_retiring_archive_days, merge_archive_days, prune_sealed_archive_days
from .facts import frame_digest
from .history_snapshot import OPEN
from .migration_guard import is_protected
from .models import (
    CombatEncounter,
    CombatFact,
    CombatIntegrity,
    CombatProfile,
    CombatRuntime,
    EquipmentInstance,
    Exploration,
)
from .party_models import AdventureEvent, AdventureMember, AdventureParty, AdventureWave
from .reservation_models import AdventurePlanningDay, AdventureReservation
from .retention_replay import personal_outcomes
from .stock_validation import stock_changes

logger = logging.getLogger(__name__)


def _validate_archive_snapshot(owner: str | None = None, actors: set[str] | None = None) -> None:
    """Fast per-actor chain, frame, and party referential integrity verification (avoids 400k-row full serialization)."""
    from .history_snapshot import verify_chain
    from .party_models import AdventureMember
    from .retention_segments import verify_personal

    if not actors:
        return
    chains = {c.pk: c for c in CombatIntegrity.objects.filter(pk__in=actors)}
    # Load any surviving retention-compacted personal_ranges for these actors so verify_personal succeeds when gaps exist.
    ranges_by_actor: dict[str, list[dict]] = {}
    for model in (CombatPartySettlement, CombatSoloSettlement):
        qs = model.objects.filter(content__has_key='archive')
        if owner is not None:
            qs = qs.filter(owner_id=owner)
        for content in qs.values_list('content', flat=True):
            for gap in ((content or {}).get('archive') or {}).get('personal_ranges') or []:
                aid = gap.get('stream_id')
                if aid in actors:
                    ranges_by_actor.setdefault(aid, []).append(gap)

    live_runs = set(
        Exploration.objects.filter(actor_id__in=actors).values_list('pk', flat=True)
    )
    for actor in sorted(actors):
        chain = chains.get(actor)
        if chain is None:
            continue
        ordered = list(
            CombatFact.objects.filter(actor_id=actor).order_by('sequence').values(
                'id', 'actor_id', 'owner_id', 'sequence', 'kind', 'exploration_id',
                'elapsed_seconds', 'payload', 'previous_hash', 'digest',
            )
        )
        chain_dict = {
            'head': chain.head,
            'digest': chain.digest,
            'owner_id': chain.owner_id,
            'archive_sequence': chain.archive_sequence,
            'archive_digest': chain.archive_digest or '',
        }
        try:
            gaps = ranges_by_actor.get(actor, [])
            if gaps:
                verify_personal(ordered, chain_dict, actor=actor, owner=chain.owner_id, ranges=gaps)
            else:
                verify_chain(ordered, chain_dict, actor, chain.owner_id)
        except ValueError as exc:
            raise SyncError(f'归档后战斗事实链校验失败：{exc}') from exc
        if any(row['exploration_id'] and row['exploration_id'] not in live_runs for row in ordered):
            raise SyncError('归档后战斗事实引用了已删除的探索')
        if chain.frame != frame_digest(actor):
            raise SyncError('归档后战斗状态指纹不一致')
    if AdventureMember.objects.filter(actor_id__in=actors).exclude(exploration_id__in=live_runs).exists():
        raise SyncError('归档后组队成员缺少对应个人探索')


def normalize_discoveries(raw) -> dict[str, list[str]]:
    data = raw if isinstance(raw, dict) else {}
    return {
        'encountered': sorted({str(x) for x in data.get('encountered', []) if x}),
        'defeated': sorted({str(x) for x in data.get('defeated', []) if x}),
        'equipment': sorted({str(x) for x in data.get('equipment', []) if x}),
    }


def merge_profile_discoveries(profile: CombatProfile, *, encountered=(), defeated=(), equipment=()) -> bool:
    current = normalize_discoveries(profile.discoveries)
    updated = {
        'encountered': sorted(set(current['encountered']) | {str(x) for x in encountered if x}),
        'defeated': sorted(set(current['defeated']) | {str(x) for x in defeated if x}),
        'equipment': sorted(set(current['equipment']) | {str(x) for x in equipment if x}),
    }
    if updated != current:
        profile.discoveries = updated
        profile.save(update_fields=['discoveries'])
        return True
    return False


def _extract_encounter_monsters(encounters) -> tuple[set[str], set[str]]:
    encountered: set[str] = set()
    defeated: set[str] = set()
    for monster, result in encounters:
        if not isinstance(monster, dict):
            continue
        ids = {u.get('id') for u in monster.get('monsters', []) if isinstance(u, dict) and u.get('id')}
        if not ids and monster.get('id'):
            ids = {monster.get('id')}
        ids = {str(x) for x in ids if x}
        encountered.update(ids)
        if isinstance(result, dict) and result.get('killed'):
            defeated.update(ids)
    return encountered, defeated


def _extract_fact_kills(facts) -> set[str]:
    defeated: set[str] = set()
    for payload in facts:
        if not isinstance(payload, dict):
            continue
        for event in payload.get('events', []):
            if (isinstance(event, dict) and event.get('kind') == 'kill'
                    and isinstance(event.get('monster'), dict) and event['monster'].get('id')):
                defeated.add(str(event['monster']['id']))
    return defeated


def _extract_settlement_kills(settlements, actor_id: str | None = None) -> dict[str, set[str]]:
    per_actor: dict[str, set[str]] = {}
    for content in settlements:
        if not isinstance(content, dict):
            continue
        for kill in content.get('kills', []):
            if not isinstance(kill, dict):
                continue
            monster = kill.get('monster') or {}
            monster_id = monster.get('id')
            if not monster_id:
                continue
            for participant in kill.get('participants', []):
                if not isinstance(participant, dict):
                    continue
                aid = str(participant.get('actor_id') or '')
                if not aid or (actor_id is not None and aid != actor_id):
                    continue
                per_actor.setdefault(aid, set()).add(str(monster_id))
    return per_actor


def _listed_equipment_ids(owner: str) -> set[str]:
    """Protect equipment referenced by ANY surviving MarketListing (reconcile_market validates sold/withdrawn too)."""
    listed: set[str] = set()
    for item in MarketListing.objects.filter(owner_id=owner).values_list('item', flat=True):
        source = (item or {}).get('source') if isinstance(item, dict) else None
        if isinstance(source, dict) and source.get('kind') == 'combat_equipment' and source.get('equipment_id'):
            listed.add(str(source['equipment_id']))
    return listed


def _kept_equipment_refs(kept_runs) -> set[str]:
    refs: set[str] = set()
    for snapshot in kept_runs:
        if not isinstance(snapshot, dict):
            continue
        for item in snapshot.get('equipment', []) or []:
            if isinstance(item, dict) and item.get('id'):
                refs.add(str(item['id']))
    return refs


def _run_touched_days(run: Exploration, depart_at, party_bounds: dict, party_days: dict) -> set:
    days = set()
    for dt in (run.created_at, run.ended_at, depart_at):
        if dt is not None:
            days.add(local_time(dt).date())
    party_id = (run.snapshot or {}).get('party_id') if isinstance(run.snapshot, dict) else None
    if party_id:
        days.update(party_days.get(party_id, set()))
        if party_id in party_bounds:
            p_created, p_ends = party_bounds[party_id]
            if p_created is not None:
                days.add(local_time(p_created).date())
            if p_ends is not None:
                days.add(local_time(p_ends).date())
    return days


def _plan_owner_archive(owner: str, profiles: list[CombatProfile], *, keep_battles: int,
                        seal_cutoff_days: int, max_parties: int, market_retention_days: int,
                        dry_run: bool, current_now) -> dict:
    """Compute a party-atomic, checkpoint-anchored, reservation-consistent archive plan for one owner.

    Decoupled from daily ResidentAnalyticsDay sealing: retiring runs on unsealed days fold their
    per-day analytics into CombatIntegrity.archive_days so completed battles can archive immediately
    while keeping only the latest `keep_battles` completed runs per actor.
    """
    today = local_time(current_now).date()
    recent_day = today - timedelta(days=max(1, int(seal_cutoff_days)))

    actor_ids = [p.pk for p in profiles]
    # Transient preparing/settling states skip the actor for this round; active/paused runs are protected
    # individually while still allowing their strictly older completed history (< anchor_cp) to retire.
    transient_busy = set(
        Exploration.objects.filter(owner_id=owner, actor_id__in=actor_ids, status__in=('preparing', 'settling'))
        .values_list('actor_id', flat=True)
    )
    open_actors = (
        set(Exploration.objects.filter(owner_id=owner, actor_id__in=actor_ids, status__in=OPEN)
            .values_list('actor_id', flat=True))
        | set(AdventureMember.objects.filter(owner_id=owner, actor_id__in=actor_ids, active=True)
              .values_list('actor_id', flat=True))
    )
    eligible_profiles = [p for p in profiles if p.pk not in transient_busy]
    eligible_actors = {p.pk for p in eligible_profiles}
    idle_profiles = [p for p in profiles if p.pk not in open_actors]

    # Load all completed runs for this owner, grouped by actor (newest first).
    all_runs = list(
        Exploration.objects.filter(owner_id=owner)
        .order_by('-ended_at', '-created_at', '-id')
    )
    runs_by_id = {r.pk: r for r in all_runs}
    completed_by_actor: dict[str, list[Exploration]] = {aid: [] for aid in actor_ids}
    protected_run_ids: set[str] = set()
    for run in all_runs:
        if run.ended_at is None or run.status in OPEN or run.actor_id not in eligible_actors:
            protected_run_ids.add(run.pk)
        else:
            completed_by_actor.setdefault(run.actor_id, []).append(run)

    # Keep latest `keep_battles` completed runs per actor.
    candidate_runs: list[Exploration] = []
    for actor, runs in completed_by_actor.items():
        for run in runs[:keep_battles]:
            protected_run_ids.add(run.pk)
        candidate_runs.extend(runs[keep_battles:])

    # Collect party metadata & member map for this owner.
    parties = list(AdventureParty.objects.filter(owner_id=owner))
    party_by_id = {p.pk: p for p in parties}
    party_bounds = {p.pk: (p.created_at, p.ends_at) for p in parties}
    party_days: dict[str, set] = {}
    for pid, day in CombatPartyDay.objects.filter(owner_id=owner).values_list('party_id', 'day'):
        party_days.setdefault(pid, set()).add(day)

    members_by_party: dict[str, set[str]] = {}
    party_by_run: dict[str, str] = {}
    for pid, run_id, active in AdventureMember.objects.filter(owner_id=owner).values_list(
        'party_id', 'exploration_id', 'active',
    ):
        members_by_party.setdefault(pid, set()).add(run_id)
        party_by_run[run_id] = pid
        if active:
            protected_run_ids.add(run_id)

    # Inspect already-sealed days so we only fold unsealed days into CombatIntegrity.archive_days
    # and skip redundant storage for historical already-sealed days.
    candidate_ids = [r.pk for r in candidate_runs]
    depart_times = dict(
        CombatFact.objects.filter(owner_id=owner, exploration_id__in=candidate_ids, kind='depart')
        .values_list('exploration_id', 'created_at')
    ) if candidate_ids else {}

    all_days: set = set()
    run_days_map: dict[str, set] = {}
    for run in candidate_runs:
        days = _run_touched_days(run, depart_times.get(run.pk), party_bounds, party_days)
        run_days_map[run.pk] = days
        all_days.update(days)

    for p in parties:
        p_days = set(party_days.get(p.pk, set()))
        if p.created_at:
            p_days.add(local_time(p.created_at).date())
        if p.ends_at:
            p_days.add(local_time(p.ends_at).date())
        party_days[p.pk] = p_days
        all_days.update(p_days)

    reservations = list(AdventureReservation.objects.filter(owner_id=owner).select_related('planning_day'))
    for res in reservations:
        if res.planning_day_id:
            all_days.add(res.planning_day.day)

    sealed = sealed_days_for(owner, all_days)
    unsealed_days = {d for d in all_days if d <= recent_day and d not in sealed}
    if unsealed_days and not dry_run:
        enqueue(owner, sorted(unsealed_days))

    unsealed_skipped = 0

    # Protect only non-completed parties; completed parties can retire immediately once all members move on.
    base_protected_party_ids: set[str] = {
        p.pk for p in parties if p.status != 'completed' or not p.ends_at
    }

    # Pre-fetch per-actor fact sequence bounds per exploration, checkpoints, and chain boundaries.
    chains_by_actor = {
        c.pk: c for c in CombatIntegrity.objects.filter(pk__in=eligible_actors)
    }
    run_seq_bounds_by_actor: dict[str, dict[str, tuple[int, int]]] = {a: {} for a in eligible_actors}
    for row in (
        CombatFact.objects.filter(owner_id=owner, actor_id__in=eligible_actors)
        .exclude(exploration_id='')
        .values('actor_id', 'exploration_id')
        .annotate(lo=Min('sequence'), hi=Max('sequence'))
    ):
        run_seq_bounds_by_actor[row['actor_id']][row['exploration_id']] = (row['lo'], row['hi'])

    checkpoints_by_actor: dict[str, list[tuple[int, str, str]]] = {a: [] for a in eligible_actors}
    for aid, seq, prev_hash, pk in (
        CombatFact.objects.filter(owner_id=owner, actor_id__in=eligible_actors, kind='checkpoint')
        .order_by('-sequence')
        .values_list('actor_id', 'sequence', 'previous_hash', 'id')
    ):
        checkpoints_by_actor[aid].append((seq, prev_hash, pk))

    latest_seq_by_actor: dict[str, int | None] = {}
    for row in (
        CombatFact.objects.filter(owner_id=owner, actor_id__in=eligible_actors)
        .values('actor_id')
        .annotate(m=Max('sequence'))
    ):
        latest_seq_by_actor[row['actor_id']] = row['m']

    # Pre-load archived settlement personal_ranges so kept archived settlements never overlap archive_sequence.
    archived_party_ranges: dict[str, list[dict]] = {}
    for pid, content in CombatPartySettlement.objects.filter(
        owner_id=owner, content__has_key='archive',
    ).values_list('id', 'content'):
        ranges = ((content or {}).get('archive') or {}).get('personal_ranges') or []
        if ranges:
            archived_party_ranges[pid] = ranges
    archived_solo_ranges: dict[str, list[dict]] = {}
    for rid, content in CombatSoloSettlement.objects.filter(
        owner_id=owner, content__has_key='archive',
    ).values_list('id', 'content'):
        ranges = ((content or {}).get('archive') or {}).get('personal_ranges') or []
        if ranges:
            archived_solo_ranges[rid] = ranges

    interleaving_item_ids = set(
        LifeInterleavingState.objects.filter(owner_id=owner).exclude(item_id__isnull=True)
        .values_list('item_id', flat=True)
    )

    # Only aged sold listings (>= market_retention_days) require paired retirement; recent sold listings
    # stay for the market UI window and remain valid under archive-aware market_sync.py once archive_sequence > 0.
    market_cutoff_day = local_time(current_now).date() - timedelta(days=max(2, int(market_retention_days)))
    market_cutoff_dt = storage_time(datetime.combine(market_cutoff_day, time.min, SHANGHAI))
    sold_listings = MarketListing.objects.filter(
        owner_id=owner, status='sold', updated_at__lt=market_cutoff_dt,
    ).values('pk')
    transfers_by_listing = {}
    for listing_id, actor, sequence, kind, transaction_id in (
        CombatFact.objects.filter(owner_id=owner, kind__in=('gear_trade_in', 'gear_trade_out'))
        .order_by().annotate(listing_id=KT('payload__listing_id'), transaction_id=KT('payload__transaction_id'))
        .filter(listing_id__in=sold_listings)
        .values_list('listing_id', 'actor_id', 'sequence', 'kind', 'transaction_id')
    ):
        transfers_by_listing.setdefault(listing_id, []).append((actor, sequence, kind, transaction_id))
    market_bounds = {}
    shared_facts = list(
        CombatFact.objects.filter(owner_id=owner, payload__has_key='shared_event_id')
        .order_by().annotate(event_id=KT('payload__shared_event_id'))
        .values_list('actor_id', 'sequence', 'event_id')
    )
    event_parties = dict(AdventureEvent.objects.filter(owner_id=owner).order_by()
                         .values_list('pk', 'party_id')) if shared_facts else {}

    # Fixed-point closure across parties, reservations, and checkpoint-anchored sequence boundaries.
    protected_party_ids = set(base_protected_party_ids)
    anchor_by_actor: dict[str, tuple[int, str, str] | None] = {a: None for a in eligible_actors}
    party_order = [p.pk for p in sorted(parties, key=lambda p: (p.ends_at or current_now, p.pk))]

    # Protection only grows. Each extra pass adds at least one run or party.
    while True:
        prev_run_count = len(protected_run_ids)
        prev_party_count = len(protected_party_ids)

        # 1. Party closure: if any member run is protected, protect the whole party and all its member runs.
        for rid in list(protected_run_ids):
            pid = party_by_run.get(rid)
            if pid:
                protected_party_ids.add(pid)
        for pid in list(protected_party_ids):
            protected_run_ids.update(members_by_party.get(pid, set()))

        # 2. Reservation closure: protect active/referenced reservations and their linked runs/parties.
        for res in reservations:
            spec = res.snapshot if isinstance(res.snapshot, dict) else {}
            res_party = spec.get('party_id') or ''
            res_runs = {
                str(m.get('run_id')) for m in (spec.get('members') or {}).values()
                if isinstance(m, dict) and m.get('run_id')
            }
            res_items = {
                str(m.get('item_id')) for m in (spec.get('members') or {}).values()
                if isinstance(m, dict) and m.get('item_id')
            }
            must_keep = (
                res.status not in ('completed', 'cancelled')
                or bool(res_items & interleaving_item_ids)
                or (res_party and res_party in protected_party_ids)
                or bool(res_runs & protected_run_ids)
            )
            if must_keep:
                if res_party:
                    protected_party_ids.add(res_party)
                    protected_run_ids.update(members_by_party.get(res_party, set()))
                protected_run_ids.update(res_runs)

        # 3. Checkpoint-anchored prefix boundary per eligible actor.
        for actor in eligible_actors:
            chain = chains_by_actor.get(actor)
            cur_base = chain.archive_sequence if chain else 0
            bounds_map = run_seq_bounds_by_actor.get(actor, {})
            seq_bounds = []
            for rid, (lo, _hi) in bounds_map.items():
                if rid in protected_run_ids:
                    seq_bounds.append(lo)
            # Also stay strictly before any kept archived settlement's personal_ranges.
            for pid in protected_party_ids:
                for gap in archived_party_ranges.get(pid, ()):
                    if gap.get('stream_id') == actor and isinstance(gap.get('first_sequence'), int):
                        seq_bounds.append(gap['first_sequence'])
            for rid in protected_run_ids:
                for gap in archived_solo_ranges.get(rid, ()):
                    if gap.get('stream_id') == actor and isinstance(gap.get('first_sequence'), int):
                        seq_bounds.append(gap['first_sequence'])

            if actor in market_bounds:
                seq_bounds.append(market_bounds[actor])
            latest_seq = latest_seq_by_actor.get(actor)
            if latest_seq is not None:
                seq_bounds.append(latest_seq)
            boundary = min(seq_bounds) if seq_bounds else 0

            # Pick highest checkpoint `cp` with `cur_base + 1 < cp.sequence <= boundary` that splits NO exploration.
            chosen = None
            for seq, prev_hash, pk in checkpoints_by_actor.get(actor, ()):
                if seq > boundary:
                    continue
                if seq <= cur_base + 1:
                    break
                if not prev_hash:
                    continue
                if any(lo < seq <= hi for lo, hi in bounds_map.values()):
                    continue
                chosen = (seq, prev_hash, pk)
                break
            anchor_by_actor[actor] = chosen

            if chosen is not None:
                anchor_seq = chosen[0]
                for rid, (_lo, hi) in bounds_map.items():
                    if hi >= anchor_seq:
                        protected_run_ids.add(rid)
            else:
                # Without a new checkpoint boundary, any run that still has CombatFact rows must stay intact.
                for rid in bounds_map:
                    protected_run_ids.add(rid)

        for actor, sequence, event_id in shared_facts:
            anchor = anchor_by_actor.get(actor)
            if event_id in event_parties and (anchor is None or sequence >= anchor[0]):
                protected_party_ids.add(event_parties[event_id])

        if len(protected_run_ids) != prev_run_count or len(protected_party_ids) != prev_party_count:
            continue
        cutoffs = {actor: anchor[0] for actor, anchor in anchor_by_actor.items() if anchor is not None}
        affected = {
            lid: facts for lid, facts in transfers_by_listing.items()
            if len(facts) == 2 and {fact[2] for fact in facts} == {'gear_trade_in', 'gear_trade_out'}
            and facts[0][3] and facts[0][3] == facts[1][3]
            and any(sequence < cutoffs.get(actor, 0) for actor, sequence, _, _ in facts)
        }
        paired = {
            lid for lid, facts in affected.items()
            if all(sequence < cutoffs.get(actor, 0) for actor, sequence, _, _ in facts)
        }
        retire_listings = set(archive_market_details(
            owner=owner, retention_days=market_retention_days, now=current_now,
            dry_run=True, listing_ids=paired, prefix_cutoffs=cutoffs,
        )['listing_ids']) if paired else set()
        if affected.keys() - retire_listings:
            for lid in sorted(affected.keys() - retire_listings):
                for actor, sequence, _, _ in affected[lid]:
                    market_bounds[actor] = min(market_bounds.get(actor, sequence), sequence)
            continue
        retire_party_ids = [pid for pid in party_order if pid not in protected_party_ids]
        deferred = retire_party_ids[max_parties:]
        if not deferred:
            break
        # A deferred party keeps its chain ranges and its members' facts.
        # Feed it back into the same closure before selecting final anchors.
        protected_party_ids.update(deferred)

    retire_party_set = set(retire_party_ids)

    retire_run_ids = [
        r.pk for r in candidate_runs
        if r.pk not in protected_run_ids
        and (party_by_run.get(r.pk) is None or party_by_run.get(r.pk) in retire_party_set)
    ]

    # Retiring reservations: completed/cancelled, unpinned, and no surviving linked runs/parties.
    retire_reservation_ids: list[str] = []
    for res in reservations:
        spec = res.snapshot if isinstance(res.snapshot, dict) else {}
        res_party = spec.get('party_id') or ''
        res_runs = {
            str(m.get('run_id')) for m in (spec.get('members') or {}).values()
            if isinstance(m, dict) and m.get('run_id')
        }
        res_items = {
            str(m.get('item_id')) for m in (spec.get('members') or {}).values()
            if isinstance(m, dict) and m.get('item_id')
        }
        if (res.status in ('completed', 'cancelled')
                and not (res_items & interleaving_item_ids)
                and (not res_party or res_party in retire_party_set or res_party not in party_by_id)
                and not (res_runs & protected_run_ids)):
            retire_reservation_ids.append(res.pk)

    # Sold EquipmentInstance eligible for pruning per idle actor (only idle actors append tail checkpoints).
    listed_equip = _listed_equipment_ids(owner)
    kept_run_equip = _kept_equipment_refs(
        Exploration.objects.filter(pk__in=protected_run_ids).values_list('snapshot', flat=True)
    ) if protected_run_ids else set()

    sold_pks_by_actor: dict[str, list[str]] = {}
    sold_templates_by_actor: dict[str, set[str]] = {}
    for profile in idle_profiles:
        actor = profile.pk
        protected_equip = set((profile.loadout or {}).values()) | listed_equip | kept_run_equip
        # Only prune sold equipment when all surviving items have frozen `rules` so append_checkpoint succeeds.
        all_items = list(
            EquipmentInstance.objects.filter(owner_id=owner, actor_id=actor)
            .values('id', 'template_id', 'sold', 'updated_at', 'rules')
        )
        eligible_eq = [
            row for row in all_items
            if row['sold'] and row['id'] not in protected_equip
        ]
        if not eligible_eq:
            continue
        eligible_ids = {row['id'] for row in eligible_eq}
        surviving_have_rules = all(bool(row['rules']) for row in all_items if row['id'] not in eligible_ids)
        if not surviving_have_rules:
            continue
        sold_pks_by_actor[actor] = [row['id'] for row in eligible_eq]
        sold_templates_by_actor[actor] = {row['template_id'] for row in eligible_eq if row.get('template_id')}

    return {
        'owner': owner,
        'eligible_profiles': eligible_profiles,
        'idle_actor_ids': {p.pk for p in idle_profiles},
        'busy_count': len(transient_busy),
        'unsealed_skipped': unsealed_skipped,
        'anchor_by_actor': anchor_by_actor,
        'retire_run_ids': retire_run_ids,
        'retire_party_ids': retire_party_ids,
        'retire_listings': retire_listings,
        'retire_reservation_ids': retire_reservation_ids,
        'sold_pks_by_actor': sold_pks_by_actor,
        'sold_templates_by_actor': sold_templates_by_actor,
        'runs_by_id': runs_by_id,
        'depart_times': depart_times,
        'run_days_map': run_days_map,
        'today': today,
        'recent_day': recent_day,
        'sealed': sealed,
    }


def _archive_owner_combat(owner: str, profiles: list[CombatProfile], *, keep_battles: int,
                          seal_cutoff_days: int, max_parties: int, market_retention_days: int,
                          dry_run: bool, current_now) -> dict:
    plan = _plan_owner_archive(
        owner, profiles,
        keep_battles=keep_battles,
        seal_cutoff_days=seal_cutoff_days,
        max_parties=max_parties,
        market_retention_days=market_retention_days,
        dry_run=dry_run,
        current_now=current_now,
    )
    anchor_by_actor = plan['anchor_by_actor']
    retire_run_ids = plan['retire_run_ids']
    retire_party_ids = plan['retire_party_ids']
    retire_listings = plan['retire_listings']
    retire_reservation_ids = plan['retire_reservation_ids']
    sold_pks_by_actor = plan['sold_pks_by_actor']

    if dry_run:
        facts_count = 0
        for actor, anchor in anchor_by_actor.items():
            if anchor is not None:
                facts_count += CombatFact.objects.filter(actor_id=actor, sequence__lt=anchor[0]).count()
        return {
            'actors_checked': len(profiles),
            'runs_retired': len(retire_run_ids),
            'facts_deleted': facts_count,
            'encounters_deleted': CombatEncounter.objects.filter(exploration_id__in=retire_run_ids).count() if retire_run_ids else 0,
            'sold_equipment_deleted': sum(len(v) for v in sold_pks_by_actor.values()),
            'parties_deleted': len(retire_party_ids),
            'waves_deleted': AdventureWave.objects.filter(party_id__in=retire_party_ids).count() if retire_party_ids else 0,
            'events_deleted': AdventureEvent.objects.filter(party_id__in=retire_party_ids).count() if retire_party_ids else 0,
            'settlements_deleted': CombatPartySettlement.objects.filter(pk__in=retire_party_ids).count() if retire_party_ids else 0,
            'market_listings_deleted': len(retire_listings),
            'reservations_deleted': len(retire_reservation_ids),
            'skipped_busy': plan['busy_count'],
            'unsealed_skipped': plan['unsealed_skipped'],
        }

    has_work = (
        any(a is not None for a in anchor_by_actor.values())
        or bool(retire_run_ids)
        or bool(retire_party_ids)
        or bool(retire_reservation_ids)
        or bool(sold_pks_by_actor)
    )
    if not has_work:
        if not dry_run:
            idle_ids = sorted(plan['idle_actor_ids'])
            if idle_ids:
                with transaction.atomic():
                    for profile in CombatProfile.objects.select_for_update().filter(pk__in=idle_ids).order_by('pk'):
                        checkpoint_before_battle(profile)
            prune_sealed_archive_days(owner=owner)
        return {
            'actors_checked': len(profiles),
            'skipped_busy': plan['busy_count'],
            'unsealed_skipped': plan['unsealed_skipped'],
        }

    eligible_actor_ids = sorted(p.pk for p in plan['eligible_profiles'])
    sold_actor_ids = sorted(sold_pks_by_actor.keys())
    with transaction.atomic():
        locked_profiles = {
            p.pk: p for p in CombatProfile.objects.select_for_update().filter(pk__in=eligible_actor_ids).order_by('pk')
        }
        locked_chains = {
            c.pk: c for c in CombatIntegrity.objects.select_for_update().filter(pk__in=eligible_actor_ids).order_by('pk')
        }
        # Re-check transient states for eligible actors, and open states for actors having sold equipment pruned.
        if (Exploration.objects.filter(owner_id=owner, actor_id__in=eligible_actor_ids, status__in=('preparing', 'settling')).exists()
                or (sold_actor_ids and (
                    Exploration.objects.filter(owner_id=owner, actor_id__in=sold_actor_ids, status__in=OPEN).exists()
                    or AdventureMember.objects.filter(owner_id=owner, actor_id__in=sold_actor_ids, active=True).exists()
                ))):
            return {
                'actors_checked': len(profiles),
                'skipped_busy': plan['busy_count'] + len(eligible_actor_ids),
                'unsealed_skipped': plan['unsealed_skipped'],
            }

        # 1. Persist discoveries BEFORE deleting any source rows.
        enc_by_actor: dict[str, set[str]] = {}
        def_by_actor: dict[str, set[str]] = {}
        if retire_run_ids:
            for actor_id, monster, result in CombatEncounter.objects.filter(
                exploration_id__in=retire_run_ids,
            ).values_list('actor_id', 'monster', 'result').iterator(chunk_size=500):
                e_set, d_set = _extract_encounter_monsters([(monster, result)])
                if e_set:
                    enc_by_actor.setdefault(actor_id, set()).update(e_set)
                if d_set:
                    def_by_actor.setdefault(actor_id, set()).update(d_set)

        for actor, anchor in anchor_by_actor.items():
            if anchor is None:
                continue
            fact_kills = _extract_fact_kills(
                CombatFact.objects.filter(actor_id=actor, sequence__lt=anchor[0], kind='round')
                .values_list('payload', flat=True).iterator(chunk_size=500)
            )
            if fact_kills:
                def_by_actor.setdefault(actor, set()).update(fact_kills)

        # Load retiring party/solo settlements (needed for both discoveries and archived personal_outcomes stock).
        retiring_party_settlements = list(
            CombatPartySettlement.objects.filter(pk__in=retire_party_ids).values_list('id', 'content')
        ) if retire_party_ids else []
        retiring_solo_settlements = list(
            CombatSoloSettlement.objects.filter(pk__in=retire_run_ids).values_list('id', 'content')
        ) if retire_run_ids else []

        if retiring_party_settlements:
            settlement_kills = _extract_settlement_kills(c for _, c in retiring_party_settlements)
            for aid, kills in settlement_kills.items():
                def_by_actor.setdefault(aid, set()).update(kills)

        for aid, profile in locked_profiles.items():
            eq_templates = set(plan['sold_templates_by_actor'].get(aid, set()))
            if 'equip.training_sword' in eq_templates:
                eq_templates.add('equip.training_sword')
            merge_profile_discoveries(
                profile,
                encountered=enc_by_actor.get(aid, ()),
                defeated=def_by_actor.get(aid, ()),
                equipment=eq_templates,
            )

        # Collect virtual outcomes from retiring retention-compacted settlements so stock stays invariant.
        retired_virtual_outcomes_by_actor: dict[str, list[dict]] = {}
        for _, content in (*retiring_party_settlements, *retiring_solo_settlements):
            if isinstance(content, dict) and 'archive' in content:
                for outcome in personal_outcomes(content):
                    retired_virtual_outcomes_by_actor.setdefault(outcome['actor_id'], []).append(outcome)

        # 1b. Fold unsealed-day analytics rollups for retiring explorations BEFORE deleting any source rows.
        retiring_runs = [plan['runs_by_id'][rid] for rid in retire_run_ids if rid in plan['runs_by_id']]
        retiring_days_delta = build_retiring_archive_days(
            owner,
            retiring_runs,
            depart_times=plan['depart_times'],
            run_days_map=plan['run_days_map'],
            sealed_days=plan['sealed'],
        )
        sealed_day_strs = {d.isoformat() for d in plan['sealed']}

        # 2. Update CombatIntegrity archive prefix boundary, archive_stock & archive_days, then delete CombatFacts < anchor.
        facts_deleted = 0
        touched_actors: set[str] = set()
        updated_days_actors: set[str] = set()
        for actor, anchor in sorted(anchor_by_actor.items()):
            if anchor is None:
                continue
            anchor_seq, anchor_prev_hash, _ = anchor
            chain = locked_chains.get(actor)
            facts_qs = CombatFact.objects.filter(actor_id=actor, sequence__lt=anchor_seq)
            fact_pks: list[str] = []
            if chain is not None:
                stock = Counter(chain.archive_stock or {})
                stock_ok = True
                for fact_id, kind, payload in facts_qs.order_by('sequence').values_list(
                    'id', 'kind', 'payload',
                ).iterator(chunk_size=1000):
                    fact_pks.append(fact_id)
                    if stock_ok:
                        try:
                            stock_changes({'kind': kind, 'payload': payload}, stock)
                        except (KeyError, TypeError, ValueError):
                            stock_ok = False
                if stock_ok:
                    for outcome in retired_virtual_outcomes_by_actor.get(actor, ()):
                        try:
                            stock_changes(outcome, stock)
                        except (KeyError, TypeError, ValueError):
                            stock_ok = False
                if fact_pks:
                    chain.archive_sequence = max(chain.archive_sequence, anchor_seq - 1)
                    chain.archive_digest = anchor_prev_hash
                    if stock_ok:
                        chain.archive_stock = dict(sorted((k, v) for k, v in stock.items() if v))
                    else:
                        chain.archive_stock = _inventory_stock(actor, owner)
                    update_fields = ['archive_sequence', 'archive_digest', 'archive_stock']
                    delta = retiring_days_delta.get(actor)
                    if delta or (isinstance(chain.archive_days, dict) and any(k in sealed_day_strs for k in chain.archive_days)):
                        merged = merge_archive_days(chain.archive_days, delta or {})
                        chain.archive_days = {k: v for k, v in merged.items() if k not in sealed_day_strs}
                        update_fields.append('archive_days')
                        updated_days_actors.add(actor)
                    chain.save(update_fields=update_fields)
                    facts_deleted += delete_with_sync_state(CombatFact, fact_pks, cold_domain='combat')
                    touched_actors.add(actor)

        # Also persist archive_days for any retiring actor whose fact_pks was empty (e.g., legacy factless run).
        for actor, delta in sorted(retiring_days_delta.items()):
            if actor in updated_days_actors:
                continue
            chain = locked_chains.get(actor)
            if chain is None:
                continue
            merged = merge_archive_days(chain.archive_days, delta)
            chain.archive_days = {k: v for k, v in merged.items() if k not in sealed_day_strs}
            chain.save(update_fields=['archive_days'])

        if retire_listings:
            market = archive_market_details(owner=owner, retention_days=market_retention_days,
                                            listing_ids=retire_listings, now=current_now)
            if market['listings_deleted'] != len(retire_listings):
                raise SyncError('装备转移事实的挂牌无法一起归档')

        # 3. Delete retired parties (events, waves, members, party days, coverage, settlements, party).
        events_deleted = 0
        waves_deleted = 0
        settlements_deleted = 0
        parties_deleted = 0
        if retire_party_ids:
            event_pks = list(AdventureEvent.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
            wave_pks = list(AdventureWave.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
            member_pks = list(AdventureMember.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
            day_pks = list(CombatPartyDay.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
            cov_pks = list(CombatPartyCoverage.objects.filter(pk__in=retire_party_ids).values_list('id', flat=True))
            settle_pks = [pk for pk, _ in retiring_party_settlements]

            events_deleted = delete_with_sync_state(AdventureEvent, event_pks, cold_domain='combat')
            waves_deleted = delete_with_sync_state(AdventureWave, wave_pks, cold_domain='combat')
            delete_with_sync_state(AdventureMember, member_pks, cold_domain='combat')
            delete_with_sync_state(CombatPartyDay, day_pks, cold_domain='combat')
            delete_with_sync_state(CombatPartyCoverage, cov_pks, cold_domain='combat')
            settlements_deleted = delete_with_sync_state(CombatPartySettlement, settle_pks, cold_domain='combat')
            parties_deleted = delete_with_sync_state(AdventureParty, retire_party_ids, cold_domain='combat')
            CombatRuntime.objects.filter(
                pk__in=retire_party_ids, authorized=False, promotion_pending=False,
            ).delete()

        # 4. Delete retired encounters, solo settlements, explorations, and runtimes.
        encounters_deleted = 0
        runs_retired = 0
        if retire_run_ids:
            for rid in retire_run_ids:
                run = plan['runs_by_id'].get(rid)
                if run:
                    touched_actors.add(run.actor_id)
            enc_pks = list(CombatEncounter.objects.filter(exploration_id__in=retire_run_ids).values_list('id', flat=True))
            encounters_deleted = delete_with_sync_state(CombatEncounter, enc_pks, cold_domain='combat')
            solo_pks = [pk for pk, _ in retiring_solo_settlements]
            delete_with_sync_state(CombatSoloSettlement, solo_pks, cold_domain='combat')
            runs_retired = delete_with_sync_state(Exploration, retire_run_ids, cold_domain='combat')
            CombatRuntime.objects.filter(
                pk__in=retire_run_ids, authorized=False, promotion_pending=False,
            ).delete()

        # 5. Delete retired reservations + their reservation LifeItems/LifeRevisions & empty aged planning days.
        reservations_deleted = 0
        if retire_reservation_ids:
            res_item_ids: list[str] = []
            for spec in AdventureReservation.objects.filter(pk__in=retire_reservation_ids).values_list('snapshot', flat=True):
                if isinstance(spec, dict):
                    for m in (spec.get('members') or {}).values():
                        if isinstance(m, dict) and m.get('item_id'):
                            res_item_ids.append(str(m['item_id']))
            res_rev_ids = list(
                LifeRevision.objects.filter(item_id__in=res_item_ids).values_list('id', flat=True)
            ) if res_item_ids else []
            delete_with_sync_state(LifeRevision, res_rev_ids, cold_domain='life')
            delete_with_sync_state(LifeItem, res_item_ids, cold_domain='life')
            reservations_deleted = delete_with_sync_state(AdventureReservation, retire_reservation_ids, cold_domain='combat')
            # Prune past planning days (< today) that have zero remaining reservations.
            used_day_ids = set(
                AdventureReservation.objects.filter(owner_id=owner).values_list('planning_day_id', flat=True)
            )
            empty_days = [
                d_pk for d_pk, day in AdventurePlanningDay.objects.filter(
                    owner_id=owner, day__lt=plan['today'],
                ).values_list('id', 'day')
                if d_pk not in used_day_ids
            ]
            delete_with_sync_state(AdventurePlanningDay, empty_days, cold_domain='combat')
            checkpoint_life()

        # 6. Delete retired sold EquipmentInstance rows.
        sold_deleted = 0
        sold_touched_actors: set[str] = set()
        for actor, eq_pks in sorted(sold_pks_by_actor.items()):
            deleted = delete_with_sync_state(EquipmentInstance, eq_pks, cold_domain='combat')
            if deleted:
                sold_deleted += deleted
                touched_actors.add(actor)
                sold_touched_actors.add(actor)

        # 7. Recompute CombatIntegrity.frame and refresh tail checkpoint if sold equipment was pruned.
        for actor in sorted(touched_actors):
            chain = locked_chains.get(actor)
            profile = locked_profiles.get(actor)
            if chain is None:
                continue
            chain.frame = frame_digest(actor)
            chain.save(update_fields=['frame'])
            if actor in sold_touched_actors and profile is not None:
                append_checkpoint(profile, force=True)

        _validate_archive_snapshot(owner, touched_actors)
        return {
            'actors_checked': len(profiles),
            'runs_retired': runs_retired,
            'facts_deleted': facts_deleted,
            'encounters_deleted': encounters_deleted,
            'sold_equipment_deleted': sold_deleted,
            'parties_deleted': parties_deleted,
            'waves_deleted': waves_deleted,
            'events_deleted': events_deleted,
            'settlements_deleted': settlements_deleted,
            'market_listings_deleted': len(retire_listings),
            'reservations_deleted': reservations_deleted,
            'skipped_busy': plan['busy_count'],
            'unsealed_skipped': plan['unsealed_skipped'],
        }


def _archive_combat_history(*, owner: str | None = None, keep_battles: int = DEFAULT_COMBAT_KEEP_BATTLES,
                           seal_cutoff_days: int = DEFAULT_SEAL_CUTOFF_DAYS,
                           market_retention_days: int = 14,
                           max_actors: int = 20, max_parties: int = 500,
                           dry_run: bool = False, now=None) -> dict:
    """Keep latest N completed battles per actor, persist discoveries, and deep-prune older combat rows."""
    current_now = now or timezone.now()
    keep_battles = max(0, int(keep_battles))
    profiles_qs = CombatProfile.objects.order_by('owner_id', 'pk')
    if owner is not None:
        profiles_qs = profiles_qs.filter(owner_id=owner)
    profiles = list(profiles_qs[:max_actors])

    by_owner: dict[str, list[CombatProfile]] = {}
    for profile in profiles:
        by_owner.setdefault(profile.owner_id, []).append(profile)

    totals = Counter()
    for oid, owner_profiles in sorted(by_owner.items()):
        stats = _archive_owner_combat(
            oid, owner_profiles,
            keep_battles=keep_battles,
            seal_cutoff_days=seal_cutoff_days,
            max_parties=max_parties,
            market_retention_days=market_retention_days,
            dry_run=dry_run,
            current_now=current_now,
        )
        totals.update(stats)

    return {
        'actors_checked': totals['actors_checked'],
        'runs_retired': totals['runs_retired'],
        'facts_deleted': totals['facts_deleted'],
        'encounters_deleted': totals['encounters_deleted'],
        'sold_equipment_deleted': totals['sold_equipment_deleted'],
        'parties_deleted': totals['parties_deleted'],
        'waves_deleted': totals['waves_deleted'],
        'events_deleted': totals['events_deleted'],
        'settlements_deleted': totals['settlements_deleted'],
        'market_listings_deleted': totals['market_listings_deleted'],
        'reservations_deleted': totals['reservations_deleted'],
        'skipped_busy': totals['skipped_busy'],
        'unsealed_skipped': totals['unsealed_skipped'],
    }


@guarded_write
def archive_combat_history(*, owner: str | None = None, keep_battles: int = DEFAULT_COMBAT_KEEP_BATTLES,
                           seal_cutoff_days: int = DEFAULT_SEAL_CUTOFF_DAYS,
                           market_retention_days: int = 14,
                           max_actors: int = 20, max_parties: int = 500,
                           dry_run: bool = False, now=None) -> dict:
    if not dry_run and is_protected():
        return {'archive_blocked': True, 'reason': 'backfill_protection'}
    options = dict(owner=owner, keep_battles=keep_battles, seal_cutoff_days=seal_cutoff_days,
                   market_retention_days=market_retention_days,
                   max_actors=max_actors, max_parties=max(0, max_parties), now=now or timezone.now())
    if dry_run:
        return _archive_combat_history(**options, dry_run=True)
    try:
        with transaction.atomic():
            return _archive_combat_history(**options, dry_run=False)
    except SyncError as exc:
        logger.warning('战斗深度归档校验失败，已回滚：%s', exc)
        return {'archive_blocked': True, 'reason': str(exc)}

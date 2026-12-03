"""Deep battle-count-based combat archiving with lossless discovery persistence."""
from collections import Counter
from datetime import datetime, time, timedelta
import logging
from django.db import transaction
from django.db.models import Min
from django.utils import timezone
from utils.sync_policy import SyncError

from ..analytics.archive import DEFAULT_SEAL_CUTOFF_DAYS, enqueue, sealed_days_for
from ..farm_gate import guarded
from ..life_time import SHANGHAI, local_time, storage_time
from ..maintenance.sync_state_prune import delete_with_sync_state
from ..market_models import MarketListing
from .analytics_models import (
    CombatPartyCoverage,
    CombatPartyDay,
    CombatPartySettlement,
    CombatSoloSettlement,
)
from .archive import _inventory_stock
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
from .stock_validation import stock_changes

DEFAULT_KEEP_BATTLES = 3
logger = logging.getLogger(__name__)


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


def _active_listed_equipment_ids(owner: str) -> set[str]:
    listed: set[str] = set()
    for item in MarketListing.objects.filter(owner_id=owner, status='active').values_list('item', flat=True):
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


def _run_touched_days(run: Exploration, depart_at, party_bounds: dict) -> set:
    days = set()
    for dt in (run.created_at, run.ended_at, depart_at):
        if dt is not None:
            days.add(local_time(dt).date())
    party_id = (run.snapshot or {}).get('party_id') if isinstance(run.snapshot, dict) else None
    if party_id and party_id in party_bounds:
        p_created, p_ends = party_bounds[party_id]
        if p_created is not None:
            days.add(local_time(p_created).date())
        if p_ends is not None:
            days.add(local_time(p_ends).date())
    return days


def _archive_single_actor(profile: CombatProfile, *, keep_battles: int,
                          seal_cutoff_days: int, dry_run: bool, current_now) -> dict:
    actor = profile.pk
    owner = profile.owner_id
    if (Exploration.objects.filter(actor_id=actor, status__in=OPEN).exists()
            or AdventureMember.objects.filter(actor_id=actor, active=True).exists()):
        return {'skipped_busy': 1}

    recent_day = local_time(current_now).date() - timedelta(days=max(1, int(seal_cutoff_days)))
    recent_cutoff = storage_time(datetime.combine(recent_day, time.min, SHANGHAI))

    completed_runs = list(
        Exploration.objects.filter(actor_id=actor, owner_id=owner, ended_at__isnull=False)
        .order_by('-ended_at', '-created_at', '-id')
    )
    kept_runs = completed_runs[:keep_battles]
    candidate_runs = completed_runs[keep_battles:]

    # Collect touched days for candidate runs and enforce sealing gate.
    candidate_ids = [r.pk for r in candidate_runs]
    depart_times = dict(
        CombatFact.objects.filter(actor_id=actor, exploration_id__in=candidate_ids, kind='depart')
        .values_list('exploration_id', 'created_at')
    ) if candidate_ids else {}
    party_ids = {
        str((r.snapshot or {}).get('party_id'))
        for r in candidate_runs
        if isinstance(r.snapshot, dict) and (r.snapshot or {}).get('party_id')
    }
    party_bounds = {
        row['id']: (row['created_at'], row['ends_at'])
        for row in AdventureParty.objects.filter(pk__in=party_ids).values('id', 'created_at', 'ends_at')
    } if party_ids else {}

    all_candidate_days = set()
    run_days_map = {}
    for run in candidate_runs:
        days = _run_touched_days(run, depart_times.get(run.pk), party_bounds)
        run_days_map[run.pk] = days
        all_candidate_days.update(days)

    sealed = sealed_days_for(owner, all_candidate_days)
    unsealed_days = {d for d in all_candidate_days if d <= recent_day and d not in sealed}
    if unsealed_days and not dry_run:
        enqueue(owner, sorted(unsealed_days))

    retire_runs = []
    unsealed_skipped = 0
    for run in candidate_runs:
        days = run_days_map[run.pk]
        if days and days.issubset(sealed):
            retire_runs.append(run)
        else:
            kept_runs.append(run)
            unsealed_skipped += 1

    kept_run_ids = {r.pk for r in kept_runs}
    retire_run_ids = {r.pk for r in retire_runs}

    # Compute strict prefix cutoff sequence for CombatFact (keeps kept runs + recent window + at least 1 tail fact).
    # Use Max(sequence where created_at < recent_cutoff) + 1 so an isolated skewed timestamp on an old row never blocks truncation.
    from django.db.models import Max
    min_kept_seq = (
        CombatFact.objects.filter(actor_id=actor, exploration_id__in=kept_run_ids)
        .aggregate(m=Min('sequence'))['m']
        if kept_run_ids else None
    )
    max_old_seq = (
        CombatFact.objects.filter(actor_id=actor, created_at__lt=recent_cutoff)
        .aggregate(m=Max('sequence'))['m']
    )
    recent_boundary = (max_old_seq + 1) if max_old_seq is not None else 1
    latest_seq = (
        CombatFact.objects.filter(actor_id=actor)
        .order_by('-sequence').values_list('sequence', flat=True).first()
    )
    seq_bounds = [s for s in (min_kept_seq, recent_boundary, latest_seq) if s is not None]
    boundary = min(seq_bounds) if seq_bounds else None

    # Never retire a run that still has a CombatFact >= boundary.
    if boundary is not None and retire_run_ids:
        late_fact_runs = set(
            CombatFact.objects.filter(
                actor_id=actor, exploration_id__in=retire_run_ids, sequence__gte=boundary,
            ).values_list('exploration_id', flat=True).distinct()
        )
        if late_fact_runs:
            retire_run_ids -= late_fact_runs
            kept_run_ids |= late_fact_runs
            retire_runs = [r for r in retire_runs if r.pk not in late_fact_runs]

    # Identify sold EquipmentInstance eligible for pruning.
    protected_equip_ids = set((profile.loadout or {}).values()) | _active_listed_equipment_ids(owner)
    protected_equip_ids |= _kept_equipment_refs(
        Exploration.objects.filter(pk__in=kept_run_ids).values_list('snapshot', flat=True)
    )
    sold_equip_candidates = list(
        EquipmentInstance.objects.filter(
            owner_id=owner, actor_id=actor, sold=True, updated_at__lt=recent_cutoff,
        ).exclude(pk__in=protected_equip_ids).values('id', 'template_id', 'snapshot', 'bound', 'updated_at')
    )
    sold_days = {local_time(row['updated_at']).date() for row in sold_equip_candidates if row.get('updated_at')}
    sealed_sold = sealed_days_for(owner, sold_days)
    sold_rows_eligible = [
        row for row in sold_equip_candidates
        if row.get('updated_at') and local_time(row['updated_at']).date() in sealed_sold
    ]
    sold_eligible_pks = [row['id'] for row in sold_rows_eligible]
    sold_equip_qs = (
        EquipmentInstance.objects.filter(pk__in=sold_eligible_pks)
        if sold_eligible_pks else EquipmentInstance.objects.none()
    )

    facts_to_delete_qs = (
        CombatFact.objects.filter(actor_id=actor, sequence__lt=boundary)
        if boundary is not None else CombatFact.objects.none()
    )
    encounters_to_delete_qs = (
        CombatEncounter.objects.filter(actor_id=actor, exploration_id__in=retire_run_ids)
        if retire_run_ids else CombatEncounter.objects.none()
    )
    solo_settlements_qs = (
        CombatSoloSettlement.objects.filter(pk__in=retire_run_ids)
        if retire_run_ids else CombatSoloSettlement.objects.none()
    )

    if dry_run:
        return {
            'runs_retired': len(retire_run_ids),
            'facts_deleted': facts_to_delete_qs.count(),
            'encounters_deleted': encounters_to_delete_qs.count(),
            'sold_equipment_deleted': sold_equip_qs.count(),
            'unsealed_skipped': unsealed_skipped,
        }

    if not retire_run_ids and not facts_to_delete_qs.exists() and not sold_equip_qs.exists():
        return {'unsealed_skipped': unsealed_skipped}

    with transaction.atomic():
        locked_profile = CombatProfile.objects.select_for_update().get(pk=actor)
        if (Exploration.objects.filter(actor_id=actor, status__in=OPEN).exists()
                or AdventureMember.objects.filter(actor_id=actor, active=True).exists()):
            return {'skipped_busy': 1}

        # 1. Persist discoveries BEFORE deleting any source rows.
        enc_set, def_set = _extract_encounter_monsters(
            encounters_to_delete_qs.values_list('monster', 'result').iterator(chunk_size=500)
        )
        def_set |= _extract_fact_kills(
            facts_to_delete_qs.filter(kind='round').values_list('payload', flat=True).iterator(chunk_size=500)
        )
        retire_party_ids = {
            str((r.snapshot or {}).get('party_id'))
            for r in retire_runs
            if isinstance(r.snapshot, dict) and (r.snapshot or {}).get('party_id')
        }
        if retire_party_ids:
            settlement_kills = _extract_settlement_kills(
                CombatPartySettlement.objects.filter(pk__in=retire_party_ids).values_list('content', flat=True),
                actor_id=actor,
            )
            def_set |= settlement_kills.get(actor, set())

        sold_rows = list(sold_equip_qs.values('id', 'template_id', 'snapshot', 'bound'))
        equip_templates = {row['template_id'] for row in sold_rows if row.get('template_id')}
        # Preserve starter sword discovery normalization parity with queries.profile_view.
        for row in sold_rows:
            if row.get('template_id') == 'equip.training_sword':
                equip_templates.add('equip.training_sword')

        merge_profile_discoveries(
            locked_profile,
            encountered=enc_set,
            defeated=def_set,
            equipment=equip_templates,
        )

        # 2. Update CombatIntegrity archive prefix boundary & stock delta before deleting facts.
        facts_deleted = 0
        chain = CombatIntegrity.objects.select_for_update().filter(pk=actor).first()
        fact_pks = []
        if boundary is not None:
            first_kept = (
                CombatFact.objects.filter(actor_id=actor, sequence__gte=boundary)
                .order_by('sequence').only('id', 'sequence', 'previous_hash').first()
            )
            if first_kept is not None and facts_to_delete_qs.exists():
                archive_seq = first_kept.sequence - 1
                archive_dig = first_kept.previous_hash or ''
                if chain is not None and archive_seq > 0 and archive_dig:
                    stock = Counter(chain.archive_stock or {})
                    stock_ok = True
                    for fact_id, kind, payload in facts_to_delete_qs.order_by('sequence').values_list(
                        'id', 'kind', 'payload',
                    ).iterator(chunk_size=1000):
                        fact_pks.append(fact_id)
                        if stock_ok:
                            try:
                                stock_changes({'kind': kind, 'payload': payload}, stock)
                            except (KeyError, TypeError, ValueError):
                                stock_ok = False
                    chain.archive_sequence = max(chain.archive_sequence, archive_seq)
                    chain.archive_digest = archive_dig
                    if stock_ok:
                        chain.archive_stock = dict(sorted((k, v) for k, v in stock.items() if v))
                    else:
                        chain.archive_stock = _inventory_stock(actor, owner)
                    chain.save(update_fields=['archive_sequence', 'archive_digest', 'archive_stock'])
                else:
                    fact_pks = list(facts_to_delete_qs.values_list('id', flat=True))
                facts_deleted = delete_with_sync_state(CombatFact, fact_pks)

        # 3. Delete retired encounters, solo settlements, explorations, runtimes, sold equipment.
        # Note: AdventureMember rows are retained until the whole AdventureParty retires so any
        # teammate with a still-kept Exploration continues to see full party membership.
        enc_pks = list(encounters_to_delete_qs.values_list('id', flat=True))
        encounters_deleted = delete_with_sync_state(CombatEncounter, enc_pks)

        solo_pks = list(solo_settlements_qs.values_list('id', flat=True))
        delete_with_sync_state(CombatSoloSettlement, solo_pks)

        runs_retired = delete_with_sync_state(Exploration, retire_run_ids)
        if retire_run_ids:
            CombatRuntime.objects.filter(
                pk__in=retire_run_ids, authorized=False, promotion_pending=False,
            ).delete()

        sold_pks = [row['id'] for row in sold_rows]
        sold_deleted = delete_with_sync_state(EquipmentInstance, sold_pks)

        # 4. Recompute actor CombatIntegrity.frame so live combat writes remain consistent and fast.
        if chain is not None:
            chain.frame = frame_digest(actor)
            chain.save(update_fields=['frame'])

        return {
            'runs_retired': runs_retired,
            'facts_deleted': facts_deleted,
            'encounters_deleted': encounters_deleted,
            'sold_equipment_deleted': sold_deleted,
            'unsealed_skipped': unsealed_skipped,
        }


def _archive_retired_parties(*, owner: str | None = None, seal_cutoff_days: int,
                             max_parties: int = 200, dry_run: bool = False, current_now) -> dict:
    """Prune completed AdventureParty records whose members have all retired from Exploration."""
    recent_day = local_time(current_now).date() - timedelta(days=max(1, int(seal_cutoff_days)))
    recent_cutoff = storage_time(datetime.combine(recent_day, time.min, SHANGHAI))

    qs = AdventureParty.objects.filter(status='completed', ends_at__lt=recent_cutoff)
    if owner is not None:
        qs = qs.filter(owner_id=owner)

    # A party can be pruned once none of its AdventureMember rows remain (all retired with Exploration)
    # OR none of its member exploration_ids exist in Exploration anymore.
    live_member_party_ids = set(
        AdventureMember.objects.filter(
            exploration_id__in=Exploration.objects.values('pk'),
        ).values_list('party_id', flat=True).distinct()
    )
    candidates = list(
        qs.exclude(pk__in=live_member_party_ids).order_by('ends_at', 'pk')[:max_parties]
    )
    if not candidates:
        return {'parties_deleted': 0, 'waves_deleted': 0, 'events_deleted': 0, 'settlements_deleted': 0}

    # Check sealing gate per owner.
    party_ids = [p.pk for p in candidates]
    day_rows_by_party: dict[str, set] = {}
    for pid, day in CombatPartyDay.objects.filter(party_id__in=party_ids).values_list('party_id', 'day'):
        day_rows_by_party.setdefault(pid, set()).add(day)

    by_owner_days: dict[str, set] = {}
    party_days_map: dict[str, set] = {}
    for p in candidates:
        days = set(day_rows_by_party.get(p.pk, set()))
        if p.created_at:
            days.add(local_time(p.created_at).date())
        if p.ends_at:
            days.add(local_time(p.ends_at).date())
        party_days_map[p.pk] = days
        by_owner_days.setdefault(p.owner_id, set()).update(days)

    sealed_by_owner = {
        oid: sealed_days_for(oid, days) for oid, days in by_owner_days.items()
    }
    retire_party_ids = [
        p.pk for p in candidates
        if party_days_map[p.pk] and party_days_map[p.pk].issubset(sealed_by_owner.get(p.owner_id, set()))
    ]
    if not retire_party_ids:
        return {'parties_deleted': 0, 'waves_deleted': 0, 'events_deleted': 0, 'settlements_deleted': 0}

    if dry_run:
        return {
            'parties_deleted': len(retire_party_ids),
            'waves_deleted': AdventureWave.objects.filter(party_id__in=retire_party_ids).count(),
            'events_deleted': AdventureEvent.objects.filter(party_id__in=retire_party_ids).count(),
            'settlements_deleted': CombatPartySettlement.objects.filter(pk__in=retire_party_ids).count(),
        }

    with transaction.atomic():
        # Double-check no Exploration references these parties.
        still_live = set(
            AdventureMember.objects.filter(
                party_id__in=retire_party_ids,
                exploration_id__in=Exploration.objects.values('pk'),
            ).values_list('party_id', flat=True).distinct()
        )
        retire_party_ids = [pid for pid in retire_party_ids if pid not in still_live]
        if not retire_party_ids:
            return {'parties_deleted': 0, 'waves_deleted': 0, 'events_deleted': 0, 'settlements_deleted': 0}

        # Persist any last discovery records from settlements before deleting them.
        kills_by_actor = _extract_settlement_kills(
            CombatPartySettlement.objects.filter(pk__in=retire_party_ids).values_list('content', flat=True)
        )
        if kills_by_actor:
            for profile in CombatProfile.objects.select_for_update().filter(pk__in=kills_by_actor.keys()):
                merge_profile_discoveries(profile, defeated=kills_by_actor[profile.pk])

        event_pks = list(AdventureEvent.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
        wave_pks = list(AdventureWave.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
        member_pks = list(AdventureMember.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
        day_pks = list(CombatPartyDay.objects.filter(party_id__in=retire_party_ids).values_list('id', flat=True))
        cov_pks = list(CombatPartyCoverage.objects.filter(pk__in=retire_party_ids).values_list('id', flat=True))
        settle_pks = list(CombatPartySettlement.objects.filter(pk__in=retire_party_ids).values_list('id', flat=True))

        events_deleted = delete_with_sync_state(AdventureEvent, event_pks)
        waves_deleted = delete_with_sync_state(AdventureWave, wave_pks)
        delete_with_sync_state(AdventureMember, member_pks)
        delete_with_sync_state(CombatPartyDay, day_pks)
        delete_with_sync_state(CombatPartyCoverage, cov_pks)
        settlements_deleted = delete_with_sync_state(CombatPartySettlement, settle_pks)
        parties_deleted = delete_with_sync_state(AdventureParty, retire_party_ids)
        CombatRuntime.objects.filter(
            pk__in=retire_party_ids, authorized=False, promotion_pending=False,
        ).delete()

        return {
            'parties_deleted': parties_deleted,
            'waves_deleted': waves_deleted,
            'events_deleted': events_deleted,
            'settlements_deleted': settlements_deleted,
        }


def _archive_combat_history(*, owner: str | None = None, keep_battles: int = DEFAULT_KEEP_BATTLES,
                           seal_cutoff_days: int = DEFAULT_SEAL_CUTOFF_DAYS,
                           max_actors: int = 20, max_parties: int = 500,
                           dry_run: bool = False, now=None) -> dict:
    """Keep latest N completed battles per actor, persist discoveries, and deep-prune older combat rows."""
    current_now = now or timezone.now()
    keep_battles = max(1, int(keep_battles))
    profiles_qs = CombatProfile.objects.order_by('pk')
    if owner is not None:
        profiles_qs = profiles_qs.filter(owner_id=owner)
    profiles = list(profiles_qs[:max_actors])

    totals = Counter()
    for profile in profiles:
        stats = _archive_single_actor(
            profile,
            keep_battles=keep_battles,
            seal_cutoff_days=seal_cutoff_days,
            dry_run=dry_run,
            current_now=current_now,
        )
        totals.update(stats)

    party_stats = _archive_retired_parties(
        owner=owner,
        seal_cutoff_days=seal_cutoff_days,
        max_parties=max_parties,
        dry_run=dry_run,
        current_now=current_now,
    )
    totals.update(party_stats)

    return {
        'actors_checked': len(profiles),
        'runs_retired': totals['runs_retired'],
        'facts_deleted': totals['facts_deleted'],
        'encounters_deleted': totals['encounters_deleted'],
        'sold_equipment_deleted': totals['sold_equipment_deleted'],
        'parties_deleted': totals['parties_deleted'],
        'waves_deleted': totals['waves_deleted'],
        'events_deleted': totals['events_deleted'],
        'settlements_deleted': totals['settlements_deleted'],
        'skipped_busy': totals['skipped_busy'],
        'unsealed_skipped': totals['unsealed_skipped'],
    }


@guarded
def archive_combat_history(*, owner: str | None = None, keep_battles: int = DEFAULT_KEEP_BATTLES,
                           seal_cutoff_days: int = DEFAULT_SEAL_CUTOFF_DAYS,
                           max_actors: int = 20, max_parties: int = 500,
                           dry_run: bool = False, now=None) -> dict:
    options = dict(owner=owner, keep_battles=keep_battles, seal_cutoff_days=seal_cutoff_days,
                   max_actors=max_actors, max_parties=max_parties, now=now or timezone.now())
    preview = _archive_combat_history(**options, dry_run=True)
    if dry_run:
        return preview
    if is_protected():
        return {'archive_blocked': True, 'reason': 'backfill_protection'}
    if not any(preview[key] for key in ('facts_deleted', 'runs_retired', 'sold_equipment_deleted', 'parties_deleted')):
        # The write pass also enqueues the missing analytics days.
        return _archive_combat_history(**options, dry_run=False)

    from .archive import markers, require_reconciled_sources
    from .retention_cleanup import _snapshot
    from .sync import validate_source

    try:
        with transaction.atomic():
            source = _snapshot()
            validate_source(source)
            result = _archive_combat_history(**options, dry_run=False)
            projected = _snapshot()
            validate_source(projected)
            # Existing WebDAV bases may still contain the pre-archive source.
            require_reconciled_sources([source], markers(projected))
            return result
    except SyncError as exc:
        logger.warning('战斗深度归档未通过同步校验，已保留来源：%s', exc)
        return {'archive_blocked': True, 'reason': str(exc)}

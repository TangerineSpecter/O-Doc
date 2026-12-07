"""Conclusion archiving for Cooking, Alchemy, and Blacksmith workshops.

Folds aged sealed workshop operations into Integrity.archived baselines (preserving exact skill experience
verification and lifetime per-recipe craft counts) and deletes retired operations, coupled energy
WorldActions, and completed parent workshop activities without creating sync tombstones.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, time, timedelta
import hashlib

from django.db import transaction
from django.utils import timezone

from system_settings.models import WorldAction
from ..alchemy_models import AlchemyCatalog, AlchemyIntegrity, AlchemyOperation, AlchemySkill
from ..alchemy_sync import checkpoint as checkpoint_alchemy_owner
from ..analytics.archive import sealed_days_for
from ..blacksmith_models import BlacksmithCatalog, BlacksmithGoal, BlacksmithIntegrity, BlacksmithOperation
from ..blacksmith_sync import checkpoint as checkpoint_blacksmith_owner
from ..combat.models import CombatFact
from ..cooking_models import CookingCatalog, CookingIntegrity, CookingOperation, CookingSkill
from ..cooking_sync import checkpoint as checkpoint_cooking_owner
from ..farm_gate import guarded_write
from ..life_time import SHANGHAI, local_time, storage_time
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


def _archive_linear_skill_workshop(
    *,
    domain: str,
    catalog_model,
    skill_model,
    op_model,
    integrity_model,
    checkpoint_owner_fn,
    energy_prefix: str,
    action_flag: str,
    energy_flag: str,
    owner: str | None,
    retention_days: int,
    max_rows: int,
    dry_run: bool,
    now,
) -> dict:
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    catalog_owners = set(
        catalog_model.objects.filter(**({'pk': owner} if owner is not None else {})).values_list('pk', flat=True)
    )
    if not catalog_owners:
        return {'operations_deleted': 0, 'actions_deleted': 0, 'cutoff_day': cutoff_day.isoformat()}

    op_qs = op_model.objects.filter(owner_id__in=catalog_owners)
    all_ops = list(op_qs.values('id', 'owner_id', 'actor_id', 'opportunity_id', 'recipe_id', 'result', 'created_at'))
    if not all_ops:
        return {'operations_deleted': 0, 'actions_deleted': 0, 'cutoff_day': cutoff_day.isoformat()}

    sealed = _sealed_owner_days(
        [(r['owner_id'], local_time(r['created_at']).date()) for r in all_ops if r['created_at'] and r['created_at'] < cutoff_dt],
        dry_run=dry_run,
    )
    integrities = {
        row.pk: row for row in integrity_model.objects.filter(pk__in=catalog_owners)
    }
    skills = {
        (row['owner_id'], row['id']): row['experience']
        for row in skill_model.objects.filter(owner_id__in=catalog_owners).values('id', 'owner_id', 'experience')
    }

    by_actor: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in all_ops:
        by_actor[(row['owner_id'], row['actor_id'])].append(row)

    retire_op_pks: list[str] = []
    retire_energy_pks: list[str] = []
    retire_opp_candidates: dict[str, set[str]] = defaultdict(set)
    surviving_opp_ids: set[str] = set()
    archived_updates: dict[str, dict] = {}
    touched_owners: set[str] = set()
    budget_left = max(1, int(max_rows))

    for (oid, actor_id), rows in sorted(by_actor.items()):
        if (oid, actor_id) not in skills:
            surviving_opp_ids.update(r['opportunity_id'] for r in rows if r['opportunity_id'])
            continue
        integrity = integrities.get(oid)
        archived_map = deepcopy(integrity.archived) if (integrity and isinstance(integrity.archived, dict)) else {}
        if oid in archived_updates:
            archived_map = archived_updates[oid]
        actor_entry = archived_map.get(actor_id)
        base_exp = int(actor_entry.get('experience', 0)) if isinstance(actor_entry, dict) else 0
        counts = Counter(actor_entry.get('counts') or {}) if isinstance(actor_entry, dict) else Counter()

        ordered = sorted(
            rows,
            key=lambda r: (
                r['result'].get('experience_before', -1) if isinstance(r['result'], dict) else -1,
                r['created_at'] or cutoff_dt,
                r['id'],
            ),
        )
        expected_exp = base_exp
        actor_retired: list[dict] = []
        for row in ordered:
            res = row['result'] if isinstance(row['result'], dict) else {}
            exp_before = res.get('experience_before')
            exp_after = res.get('experience_after')
            is_eligible = (
                budget_left > 0
                and row['created_at'] is not None
                and row['created_at'] < cutoff_dt
                and local_time(row['created_at']).date() in sealed.get(oid, set())
                and type(exp_before) is int
                and type(exp_after) is int
                and exp_before == expected_exp
                and exp_after >= expected_exp
            )
            if not is_eligible:
                break
            expected_exp = exp_after
            actor_retired.append(row)
            budget_left -= 1

        retired_set = {r['id'] for r in actor_retired}
        for row in ordered:
            if row['id'] not in retired_set and row['opportunity_id']:
                surviving_opp_ids.add(row['opportunity_id'])

        if actor_retired:
            for row in actor_retired:
                retire_op_pks.append(row['id'])
                retire_energy_pks.append(hashlib.sha256(f'{energy_prefix}:{row["id"]}'.encode()).hexdigest())
                if row['opportunity_id']:
                    retire_opp_candidates[oid].add(row['opportunity_id'])
                if row.get('recipe_id'):
                    counts[str(row['recipe_id'])] += 1
            archived_map[actor_id] = {
                'experience': expected_exp,
                'counts': dict(sorted((k, v) for k, v in counts.items() if v > 0)),
            }
            archived_updates[oid] = archived_map
            touched_owners.add(oid)

    # Also locate terminal aged sealed parent workshop WorldActions no longer referenced by any surviving operation.
    parent_action_pks: list[str] = []
    parent_owners: set[str] = set()
    parent_qs = (
        WorldAction.objects.filter(
            **{f'snapshot__{action_flag}': True},
            created_at__lt=cutoff_dt,
        )
        .exclude(status='claimed')
    )
    if owner is not None:
        parent_qs = parent_qs.filter(snapshot__owner_id=owner)
    parent_candidates = list(
        parent_qs.order_by('created_at', 'pk').values('id', 'snapshot', 'created_at')[:max_rows]
    )
    parent_sealed = _sealed_owner_days(
        [
            ((r['snapshot'] or {}).get('owner_id', ''), local_time(r['created_at']).date())
            for r in parent_candidates if r['created_at']
        ],
        dry_run=dry_run,
    )
    for row in parent_candidates:
        oid = str((row['snapshot'] or {}).get('owner_id') or '')
        if oid not in catalog_owners:
            continue
        if row['id'] in surviving_opp_ids:
            continue
        if row['created_at'] and local_time(row['created_at']).date() in parent_sealed.get(oid, set()):
            parent_action_pks.append(row['id'])
            parent_owners.add(oid)

    all_action_pks = list(dict.fromkeys([*retire_energy_pks, *parent_action_pks]))
    if dry_run:
        existing_actions = (
            WorldAction.objects.filter(pk__in=all_action_pks).count() if all_action_pks else 0
        )
        return {
            'operations_deleted': len(retire_op_pks),
            'actions_deleted': existing_actions,
            'cutoff_day': cutoff_day.isoformat(),
        }

    if not retire_op_pks and not parent_action_pks:
        return {'operations_deleted': 0, 'actions_deleted': 0, 'cutoff_day': cutoff_day.isoformat()}

    with transaction.atomic():
        for oid, archived_map in sorted(archived_updates.items()):
            integrity, _ = integrity_model.objects.select_for_update().get_or_create(pk=oid)
            integrity.archived = archived_map
            integrity.save(update_fields=['archived'])
        ops_deleted = delete_with_sync_state(op_model, retire_op_pks, cold_domain=domain)
        actions_deleted = delete_with_sync_state(WorldAction, all_action_pks, cold_domain=domain)
        for oid in sorted(touched_owners | parent_owners):
            checkpoint_owner_fn(oid)

    return {
        'operations_deleted': ops_deleted,
        'actions_deleted': actions_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }


@guarded_write
def archive_cooking_operations(*, owner: str | None = None, retention_days: int = 3,
                               max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Fold aged sealed CookingOperations into CookingIntegrity.archived and prune operations & energy actions."""
    return _archive_linear_skill_workshop(
        domain='cooking',
        catalog_model=CookingCatalog,
        skill_model=CookingSkill,
        op_model=CookingOperation,
        integrity_model=CookingIntegrity,
        checkpoint_owner_fn=checkpoint_cooking_owner,
        energy_prefix='cooking-energy',
        action_flag='cooking',
        energy_flag='cooking_energy',
        owner=owner,
        retention_days=retention_days,
        max_rows=max_rows,
        dry_run=dry_run,
        now=now,
    )


@guarded_write
def archive_alchemy_operations(*, owner: str | None = None, retention_days: int = 3,
                               max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Fold aged sealed AlchemyOperations into AlchemyIntegrity.archived and prune operations & energy actions."""
    return _archive_linear_skill_workshop(
        domain='alchemy',
        catalog_model=AlchemyCatalog,
        skill_model=AlchemySkill,
        op_model=AlchemyOperation,
        integrity_model=AlchemyIntegrity,
        checkpoint_owner_fn=checkpoint_alchemy_owner,
        energy_prefix='alchemy-energy',
        action_flag='alchemy',
        energy_flag='alchemy_energy',
        owner=owner,
        retention_days=retention_days,
        max_rows=max_rows,
        dry_run=dry_run,
        now=now,
    )


@guarded_write
def archive_blacksmith_operations(*, owner: str | None = None, retention_days: int = 3,
                                  max_rows: int = 20000, dry_run: bool = False, now=None) -> dict:
    """Fold aged sealed terminal Blacksmith activities/operations/goals once combat forge facts have retired."""
    cutoff_day, cutoff_dt = _cutoff_for(retention_days, now)
    catalog_owners = set(
        BlacksmithCatalog.objects.filter(**({'pk': owner} if owner is not None else {})).values_list('pk', flat=True)
    )
    if not catalog_owners:
        return {
            'operations_deleted': 0, 'goals_deleted': 0, 'actions_deleted': 0,
            'cutoff_day': cutoff_day.isoformat(),
        }

    action_qs = WorldAction.objects.filter(snapshot__blacksmith=True)
    if owner is not None:
        action_qs = action_qs.filter(snapshot__owner_id=owner)
    all_actions = list(action_qs.values('id', 'actor_id', 'status', 'snapshot', 'created_at'))
    if not all_actions:
        return {
            'operations_deleted': 0, 'goals_deleted': 0, 'actions_deleted': 0,
            'cutoff_day': cutoff_day.isoformat(),
        }

    all_ops = list(
        BlacksmithOperation.objects.filter(owner_id__in=catalog_owners).values(
            'id', 'owner_id', 'actor_id', 'opportunity_id', 'recipe_id', 'result', 'created_at',
        )
    )
    ops_by_action: dict[str, list[dict]] = defaultdict(list)
    op_goal_refs: dict[str, set[str]] = defaultdict(set)
    for op in all_ops:
        ops_by_action[op['opportunity_id']].append(op)
        gid = (op['result'] or {}).get('goal_id') if isinstance(op['result'], dict) else None
        if gid:
            op_goal_refs[str(gid)].add(op['opportunity_id'])

    all_goals = {
        row['id']: row
        for row in BlacksmithGoal.objects.filter(owner_id__in=catalog_owners).values('id', 'owner_id', 'status', 'operation_id')
    }
    # Surviving CombatFact(kind='forge') requires its BlacksmithOperation to remain (combat/sync.py:169).
    forge_fact_pks = set(
        CombatFact.objects.filter(
            owner_id__in=catalog_owners, kind='forge',
        ).values_list('pk', flat=True)
    )

    sealed = _sealed_owner_days(
        [
            (str((a['snapshot'] or {}).get('owner_id') or ''), local_time(a['created_at']).date())
            for a in all_actions if a['created_at'] and a['created_at'] < cutoff_dt
        ],
        dry_run=dry_run,
    )

    # Map registered goals per action so we never delete an action that owns an active goal or a goal used by a surviving action.
    reg_goals_by_action: dict[str, set[str]] = {}
    for a in all_actions:
        snap = a['snapshot'] if isinstance(a['snapshot'], dict) else {}
        gids = {
            str(d['goal_id']) for d in (snap.get('decisions') or [])
            if isinstance(d, dict) and d.get('goal_id')
        }
        reg_goals_by_action[a['id']] = gids

    retire_action_pks: list[str] = []
    retire_op_rows: list[dict] = []
    retire_energy_pks: list[str] = []
    retire_goal_candidates: set[str] = set()
    budget_left = max(1, int(max_rows))

    for a in sorted(all_actions, key=lambda r: (r['created_at'] or cutoff_dt, r['id'])):
        if budget_left <= 0:
            break
        snap = a['snapshot'] if isinstance(a['snapshot'], dict) else {}
        oid = str(snap.get('owner_id') or '')
        if oid not in catalog_owners:
            continue
        if a['status'] == 'claimed' or snap.get('phase') != 'done':
            continue
        if not a['created_at'] or a['created_at'] >= cutoff_dt:
            continue
        if local_time(a['created_at']).date() not in sealed.get(oid, set()):
            continue

        linked_ops = ops_by_action.get(a['id'], [])
        if any(f'blacksmith:{op["id"]}' in forge_fact_pks for op in linked_ops):
            continue
        if any(
            op['created_at'] is None or op['created_at'] >= cutoff_dt
            or local_time(op['created_at']).date() not in sealed.get(oid, set())
            for op in linked_ops
        ):
            continue

        reg_goals = reg_goals_by_action.get(a['id'], set())
        # Never retire if any goal registered by this action is still active (waiting to be crafted).
        if any(all_goals.get(gid, {}).get('status') == 'active' for gid in reg_goals):
            continue

        retire_action_pks.append(a['id'])
        retire_op_rows.extend(linked_ops)
        for op in linked_ops:
            retire_energy_pks.append(hashlib.sha256(f'blacksmith-energy:{op["id"]}'.encode()).hexdigest())
        retire_goal_candidates.update(reg_goals)
        budget_left -= max(1, len(linked_ops) + 1)

    retire_action_set = set(retire_action_pks)
    # Protect any goal still referenced by a surviving action's decisions or surviving operation.
    surviving_goal_refs: set[str] = set()
    for a in all_actions:
        if a['id'] not in retire_action_set:
            surviving_goal_refs.update(reg_goals_by_action.get(a['id'], set()))
            snap = a['snapshot'] if isinstance(a['snapshot'], dict) else {}
            cur_gid = (snap.get('current') or {}).get('goal_id') if isinstance(snap.get('current'), dict) else None
            if cur_gid:
                surviving_goal_refs.add(str(cur_gid))
    for gid, opp_ids in op_goal_refs.items():
        if any(oid not in retire_action_set for oid in opp_ids):
            surviving_goal_refs.add(gid)

    # Also ensure we don't retire an action if one of its goals is referenced by a surviving action/operation.
    blocked_goals = retire_goal_candidates & surviving_goal_refs
    if blocked_goals:
        blocked_actions = {aid for aid in retire_action_pks if reg_goals_by_action.get(aid, set()) & blocked_goals}
        if blocked_actions:
            retire_action_pks = [aid for aid in retire_action_pks if aid not in blocked_actions]
            retire_action_set = set(retire_action_pks)
            retire_op_rows = [op for op in retire_op_rows if op['opportunity_id'] in retire_action_set]
            retire_energy_pks = [
                hashlib.sha256(f'blacksmith-energy:{op["id"]}'.encode()).hexdigest() for op in retire_op_rows
            ]
            retire_goal_candidates = set()
            for aid in retire_action_pks:
                retire_goal_candidates.update(reg_goals_by_action.get(aid, set()))

    retire_goal_pks = sorted(gid for gid in retire_goal_candidates if gid in all_goals and gid not in surviving_goal_refs)
    retire_op_pks = [op['id'] for op in retire_op_rows]
    all_action_pks = list(dict.fromkeys([*retire_energy_pks, *retire_action_pks]))

    if dry_run:
        return {
            'operations_deleted': len(retire_op_pks),
            'goals_deleted': len(retire_goal_pks),
            'actions_deleted': WorldAction.objects.filter(pk__in=all_action_pks).count() if all_action_pks else 0,
            'cutoff_day': cutoff_day.isoformat(),
        }

    if not retire_action_pks and not retire_op_pks and not retire_goal_pks:
        return {
            'operations_deleted': 0, 'goals_deleted': 0, 'actions_deleted': 0,
            'cutoff_day': cutoff_day.isoformat(),
        }

    touched_owners: set[str] = set()
    counts_by_owner_actor: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for op in retire_op_rows:
        touched_owners.add(op['owner_id'])
        if op.get('recipe_id'):
            counts_by_owner_actor[(op['owner_id'], op['actor_id'])][str(op['recipe_id'])] += 1
    for a in all_actions:
        if a['id'] in retire_action_set:
            oid = str((a['snapshot'] or {}).get('owner_id') or '')
            if oid in catalog_owners:
                touched_owners.add(oid)

    with transaction.atomic():
        for oid in sorted(touched_owners):
            actor_deltas = {actor: cnt for (o, actor), cnt in counts_by_owner_actor.items() if o == oid}
            if actor_deltas:
                integrity, _ = BlacksmithIntegrity.objects.select_for_update().get_or_create(pk=oid)
                archived_map = deepcopy(integrity.archived) if isinstance(integrity.archived, dict) else {}
                for actor, delta in sorted(actor_deltas.items()):
                    entry = archived_map.get(actor)
                    counts = Counter(entry.get('counts') or {}) if isinstance(entry, dict) else Counter()
                    counts.update(delta)
                    archived_map[actor] = {'counts': dict(sorted((k, v) for k, v in counts.items() if v > 0))}
                integrity.archived = archived_map
                integrity.save(update_fields=['archived'])
        ops_deleted = delete_with_sync_state(BlacksmithOperation, retire_op_pks, cold_domain='blacksmith')
        goals_deleted = delete_with_sync_state(BlacksmithGoal, retire_goal_pks, cold_domain='blacksmith')
        actions_deleted = delete_with_sync_state(WorldAction, all_action_pks, cold_domain='blacksmith')
        for oid in sorted(touched_owners):
            checkpoint_blacksmith_owner(oid)

    return {
        'operations_deleted': ops_deleted,
        'goals_deleted': goals_deleted,
        'actions_deleted': actions_deleted,
        'cutoff_day': cutoff_day.isoformat(),
    }

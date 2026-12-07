"""Per-day combat analytics rollup folded into CombatIntegrity.archive_days on immediate battle archive.

Stores only unsealed days so combat archiving never waits for midnight or daily ResidentAnalyticsDay sealing,
and automatically prunes days once ResidentAnalyticsDay seals them.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import date, time, timedelta

from ..life_time import local_time
from .analytics_eligibility import finished_explorations
from .models import CombatIntegrity, Exploration

COMBAT_SUM_KEYS = (
    'explorations', 'settled', 'completed', 'fallen', 'recalled', 'exhausted', 'otherEnded',
    'kills', 'bossKills', 'experience', 'elapsedSeconds', 'energy', 'potions',
)
TOP_SUM_KEYS = ('departures', 'ended', 'wins', 'teamWins')


def _nonneg_int(value) -> int:
    return value if type(value) is int and value >= 0 else 0


def empty_day_entry() -> dict:
    return {
        'departures': 0,
        'ended': 0,
        'wins': 0,
        'teamWins': 0,
        'combat': {
            **dict.fromkeys(COMBAT_SUM_KEYS, 0),
            'longestSeconds': 0,
            'destinations': [],
            'monsters': {},
        },
    }


def validate_archive_days(raw) -> None:
    """Validate CombatIntegrity.archive_days shape during WebDAV snapshot verification."""
    if raw is None or raw == {}:
        return
    if not isinstance(raw, dict):
        raise ValueError('战斗归档日汇总格式无效')
    for day_str, entry in raw.items():
        if not isinstance(day_str, str) or date.fromisoformat(day_str).isoformat() != day_str:
            raise ValueError('战斗归档日汇总日期无效')
        if not isinstance(entry, dict):
            raise ValueError('战斗归档日汇总条目无效')
        for key in TOP_SUM_KEYS:
            val = entry.get(key, 0)
            if type(val) is not int or val < 0:
                raise ValueError('战斗归档日汇总计数无效')
        combat = entry.get('combat')
        if combat is None:
            continue
        if not isinstance(combat, dict):
            raise ValueError('战斗归档日战斗明细无效')
        for key in (*COMBAT_SUM_KEYS, 'longestSeconds'):
            val = combat.get(key, 0)
            if type(val) is not int or val < 0:
                raise ValueError('战斗归档日战斗计数无效')
        destinations = combat.get('destinations', [])
        if not isinstance(destinations, list) or any(not isinstance(item, str) or not item for item in destinations):
            raise ValueError('战斗归档日副本列表无效')
        monsters = combat.get('monsters', {})
        if not isinstance(monsters, dict):
            raise ValueError('战斗归档日魔物汇总无效')
        for mid, detail in monsters.items():
            if (not isinstance(mid, str) or not mid or not isinstance(detail, dict)
                    or not isinstance(detail.get('id'), str) or not isinstance(detail.get('name'), str)
                    or type(detail.get('kills')) is not int or detail['kills'] < 0
                    or type(detail.get('highestLevel')) is not int or detail['highestLevel'] < 0):
                raise ValueError('战斗归档日魔物条目无效')


def merge_archive_days(existing: dict | None, delta: dict[str, dict]) -> dict:
    """Merge per-day delta buckets into an actor's CombatIntegrity.archive_days."""
    result = deepcopy(existing) if isinstance(existing, dict) else {}
    for day_str, add in delta.items():
        target = result.setdefault(day_str, empty_day_entry())
        for key in TOP_SUM_KEYS:
            target[key] = _nonneg_int(target.get(key)) + _nonneg_int(add.get(key))
        t_combat = target.setdefault('combat', empty_day_entry()['combat'])
        a_combat = add.get('combat') or {}
        for key in COMBAT_SUM_KEYS:
            t_combat[key] = _nonneg_int(t_combat.get(key)) + _nonneg_int(a_combat.get(key))
        t_combat['longestSeconds'] = max(
            _nonneg_int(t_combat.get('longestSeconds')),
            _nonneg_int(a_combat.get('longestSeconds')),
        )
        dests = set(t_combat.get('destinations') or ())
        dests.update(d for d in (a_combat.get('destinations') or ()) if isinstance(d, str) and d)
        t_combat['destinations'] = sorted(dests)
        t_monsters = t_combat.setdefault('monsters', {})
        for mid, detail in (a_combat.get('monsters') or {}).items():
            cur = t_monsters.setdefault(mid, {
                'id': detail.get('id') or mid,
                'name': detail.get('name') or '未记录魔物',
                'kills': 0,
                'highestLevel': 0,
            })
            cur['kills'] = _nonneg_int(cur.get('kills')) + _nonneg_int(detail.get('kills'))
            cur['highestLevel'] = max(
                _nonneg_int(cur.get('highestLevel')),
                _nonneg_int(detail.get('highestLevel')),
            )
            if detail.get('name') and cur.get('name') == '未记录魔物':
                cur['name'] = detail['name']
    return dict(sorted(result.items()))


def build_retiring_archive_days(owner: str, retire_runs: list[Exploration], *,
                                depart_times: dict[str, object],
                                run_days_map: dict[str, set[date]],
                                sealed_days: set[date]) -> dict[str, dict[str, dict]]:
    """Compute per-actor unsealed-day analytics rollups for retiring explorations BEFORE deletion."""
    if not retire_runs:
        return {}
    finished_ids = set(
        finished_explorations(
            Exploration.objects.filter(pk__in=[r.pk for r in retire_runs]), owner,
        ).values_list('pk', flat=True)
    )
    if not finished_ids:
        return {}

    unsealed_runs: list[Exploration] = []
    unsealed_days: set[date] = set()
    depart_day_by_run: dict[str, date | None] = {}
    ended_day_by_run: dict[str, date | None] = {}

    for run in retire_runs:
        if run.pk not in finished_ids:
            continue
        dep_dt = depart_times.get(run.pk)
        dep_day = local_time(dep_dt).date() if dep_dt is not None else None
        end_day = local_time(run.ended_at).date() if run.ended_at is not None else None
        depart_day_by_run[run.pk] = dep_day
        ended_day_by_run[run.pk] = end_day
        touched = set(run_days_map.get(run.pk) or set())
        if dep_day is not None:
            touched.add(dep_day)
        if end_day is not None:
            touched.add(end_day)
        missing = touched - sealed_days
        if missing:
            unsealed_runs.append(run)
            unsealed_days.update(missing)

    if not unsealed_runs:
        return {}

    from ..analytics.combat_kills import load_combat_kills
    from ..analytics.day_projection import day_bounds

    delta: dict[str, dict[str, dict]] = {}

    def bucket(actor_id: str, day_obj: date) -> dict:
        return delta.setdefault(actor_id, {}).setdefault(day_obj.isoformat(), empty_day_entry())

    # 1. Departure-cohort combat stats (only for runs departing on an unsealed day).
    depart_unsealed_runs = [
        run for run in unsealed_runs
        if depart_day_by_run.get(run.pk) is not None and depart_day_by_run[run.pk] not in sealed_days
    ]
    kills_by_actor_run: dict[tuple[str, str], list] = defaultdict(list)
    if depart_unsealed_runs:
        seen_kill_keys = set()
        for kill in load_combat_kills(
            owner,
            exploration_ids=[r.pk for r in depart_unsealed_runs],
            include_daily=True,
        ):
            dedup_key = (kill.actor_id, kill.exploration_id, kill.identity)
            if dedup_key in seen_kill_keys:
                continue
            seen_kill_keys.add(dedup_key)
            kills_by_actor_run[(kill.actor_id, kill.exploration_id)].append(kill)

        for run in depart_unsealed_runs:
            dep_day = depart_day_by_run[run.pk]
            entry = bucket(run.actor_id, dep_day)
            entry['departures'] += 1
            c = entry['combat']
            c['explorations'] += 1
            c['settled'] += 1
            status_key = run.status if run.status in ('completed', 'fallen', 'recalled', 'exhausted') else 'otherEnded'
            c[status_key] += 1
            result = run.result or {}
            c['kills'] += _nonneg_int(result.get('kills'))
            c['experience'] += _nonneg_int(result.get('experience'))
            elapsed = _nonneg_int(run.elapsed_seconds)
            c['elapsedSeconds'] += elapsed
            c['longestSeconds'] = max(c['longestSeconds'], elapsed)
            c['energy'] += _nonneg_int(result.get('energy'))
            c['potions'] += sum(_nonneg_int(v) for v in (result.get('potions_used') or {}).values())
            c['potions'] += sum(_nonneg_int(v) for v in (result.get('elixirs_used') or {}).values())
            dest = ((run.snapshot or {}).get('plan') or {}).get('dungeon_id')
            if dest and dest not in c['destinations']:
                c['destinations'].append(dest)
                c['destinations'].sort()
            for kill in kills_by_actor_run.get((run.actor_id, run.pk), ()):
                monster = kill.monster or {}
                mid = monster.get('id') or 'unknown'
                detail = c['monsters'].setdefault(mid, {
                    'id': mid,
                    'name': monster.get('name') or '未记录魔物',
                    'kills': 0,
                    'highestLevel': 0,
                })
                detail['kills'] += kill.count
                detail['highestLevel'] = max(detail['highestLevel'], _nonneg_int(monster.get('level')))
                if monster.get('rank') == 'boss':
                    c['bossKills'] += kill.count

    # 2. Ended-day completion outcomes.
    for run in unsealed_runs:
        end_day = ended_day_by_run.get(run.pk)
        if end_day is not None and end_day not in sealed_days:
            bucket(run.actor_id, end_day)['ended'] += 1

    # 3. Occurrence-day kills (per-actor wins + deduplicated village teamWins).
    unsealed_run_ids = [r.pk for r in unsealed_runs]
    for day_obj in sorted(unsealed_days):
        start, end = day_bounds(day_obj)
        by_identity: dict[str, dict[str, int]] = defaultdict(dict)
        for kill in load_combat_kills(
            owner,
            exploration_ids=unsealed_run_ids,
            start=start,
            end=end,
            include_daily=True,
            include_monster=False,
        ):
            by_identity[kill.identity][kill.actor_id] = kill.count
        for actor_counts in by_identity.values():
            if not actor_counts:
                continue
            for aid, cnt in actor_counts.items():
                bucket(aid, day_obj)['wins'] += cnt
            leader = min(actor_counts.keys())
            bucket(leader, day_obj)['teamWins'] += actor_counts[leader]

    return delta


def archived_combat_days(owner: str, start, end, actor_ids=None):
    """Yield (actor_id, day_str, entry) for archived unsealed combat days within [start, end)."""
    first_at = local_time(start)
    first = (first_at.date() + timedelta(days=first_at.time() != time.min)).isoformat()
    last = local_time(end).date().isoformat()
    qs = CombatIntegrity.objects.filter(owner_id=owner).exclude(archive_days={})
    if actor_ids is not None:
        qs = qs.filter(pk__in=actor_ids)
    for actor_id, days_map in qs.values_list('pk', 'archive_days'):
        if not isinstance(days_map, dict):
            continue
        for day_str, entry in sorted(days_map.items()):
            if first <= day_str < last and isinstance(entry, dict):
                yield actor_id, day_str, entry


def prune_sealed_archive_days(owner: str | None = None, sealed_days_by_owner: dict[str, set[date]] | None = None) -> int:
    """Drop sealed day keys from CombatIntegrity.archive_days once ResidentAnalyticsDay freezes them."""
    from django.db import transaction
    from ..analytics.archive import sealed_days_for
    from ..farm_gate import farm_gate

    with farm_gate(), transaction.atomic():
        qs = CombatIntegrity.objects.exclude(archive_days={})
        if owner is not None:
            qs = qs.filter(owner_id=owner)
        rows = list(qs.select_for_update().order_by('owner_id', 'pk'))
        if not rows:
            return 0

        days_by_owner: dict[str, set[date]] = defaultdict(set)
        for row in rows:
            if isinstance(row.archive_days, dict):
                for day_str in row.archive_days:
                    try:
                        days_by_owner[row.owner_id].add(date.fromisoformat(day_str))
                    except ValueError:
                        continue

        pruned_keys = 0
        for oid, all_days in days_by_owner.items():
            sealed = (
                sealed_days_by_owner.get(oid)
                if sealed_days_by_owner is not None and oid in sealed_days_by_owner
                else sealed_days_for(oid, all_days)
            )
            if not sealed:
                continue
            sealed_strs = {d.isoformat() for d in sealed}
            for row in rows:
                if row.owner_id != oid or not isinstance(row.archive_days, dict):
                    continue
                remaining = {k: v for k, v in row.archive_days.items() if k not in sealed_strs}
                removed = len(row.archive_days) - len(remaining)
                if removed:
                    row.archive_days = remaining
                    row.save(update_fields=['archive_days'])
                    pruned_keys += removed
        return pruned_keys

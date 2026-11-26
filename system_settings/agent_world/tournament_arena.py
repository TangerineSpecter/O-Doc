"""Arena balance rules for isolated tournament duels: soft level balance, HP/MP scaling, supplies, and momentum."""
from __future__ import annotations

import math
from copy import deepcopy
from .combat import attributes, engine, equipment
from .combat.effects import status

SOFT_LEVEL_COMPRESS = 0.70
MOMENTUM_START_ROUND = 12
MOMENTUM_STEP = 0.05
MOMENTUM_CAP = 1.0
ARENA_POTION_NAME = '擂台疗伤药'
ARENA_POTION_THRESHOLD = 0.40
ARENA_POTION_RATIO = 0.22

ARENA_ELIXIRS = (
    {
        'id': 'iron',
        'name': '擂台铁壁秘药',
        'trigger': 'opening',
        'summary': '减伤 +15%（4轮）',
        'states': [{'code': 'modifier', 'stat': 'reduction', 'value': 0.15, 'group': 'arena_elixir:iron', 'duration': 4}],
    },
    {
        'id': 'fury',
        'name': '擂台狂暴秘药',
        'trigger': 'opening',
        'summary': '双攻 +15%、暴击 +8%（4轮）',
        'states': [
            {'code': 'modifier', 'stat': 'attack', 'value': 0.15, 'group': 'arena_elixir:fury_atk', 'duration': 4},
            {'code': 'modifier', 'stat': 'critical', 'value': 0.08, 'group': 'arena_elixir:fury_crit', 'duration': 4},
        ],
    },
    {
        'id': 'focus',
        'name': '擂台灵思秘药',
        'trigger': 'opening',
        'summary': '暴伤 +25%、命中 +8%（4轮）',
        'states': [
            {'code': 'modifier', 'stat': 'critical_damage', 'value': 0.25, 'group': 'arena_elixir:focus_cd', 'duration': 4},
            {'code': 'modifier', 'stat': 'accuracy', 'value': 0.08, 'group': 'arena_elixir:focus_acc', 'duration': 4},
        ],
    },
    {
        'id': 'aegis',
        'name': '擂台护盾秘药',
        'trigger': 'hp_below_65',
        'summary': '护盾 16% 最大生命（3轮）',
        'shield_ratio': 0.16,
        'duration': 3,
    },
    {
        'id': 'regen',
        'name': '擂台再生秘药',
        'trigger': 'hp_below_70',
        'summary': '每轮恢复 5% 最大生命（4轮）',
        'hot_ratio': 0.05,
        'duration': 4,
    },
)


def arena_role(catalog, job_id: str | None) -> tuple[str, float, float]:
    """Return (role_label, hp_multiplier, mp_multiplier) for tournament pacing."""
    if not job_id or job_id not in catalog.index.get('professions', {}):
        return ('擂台竞技', 2.10, 1.50)
    path = set(catalog.path(job_id))
    if 'job.musician' in path:
        return ('乐律辅助', 1.65, 1.50)
    if 'job.cleric' in path:
        return ('圣职治疗', 1.85, 1.50)
    if 'job.naturalist' in path:
        return ('自然守护', 2.05, 1.50)
    if 'job.priest' in path:
        return ('圣职续航', 1.85, 1.50)
    if 'job.warrior' in path:
        return ('近战重装', 2.15, 2.20)
    if 'job.ranger' in path:
        return ('敏捷输出', 2.25, 2.20)
    return ('法术爆发', 2.10, 1.40)


def soft_balance_levels(left_level: int, right_level: int, compress: float = SOFT_LEVEL_COMPRESS) -> tuple[int, int]:
    """Compress level gap toward the pair average while keeping mild progression edge."""
    if left_level == right_level:
        return left_level, right_level
    average = (left_level + right_level) / 2
    keep = 1.0 - compress
    return (
        max(1, min(99, round(average + (left_level - average) * keep))),
        max(1, min(99, round(average + (right_level - average) * keep))),
    )


def _replay_progress(catalog, job_id: str, target_level: int) -> dict:
    path = catalog.path(job_id)
    stage_jobs = [catalog.row('professions', jid) for jid in path]
    progress = attributes.initial()
    for reached in range(2, target_level + 1):
        holder = stage_jobs[0]
        for stage_job in stage_jobs[1:]:
            if reached > int(stage_job['required_level']):
                holder = stage_job
        for stat in attributes.STATS:
            progress['stats'][stat] += int(holder[stat + '_growth'])
        progress['fixed_hp'] += int(holder['hp_growth'])
        progress['fixed_mp'] += int(holder['mp_growth'])
    progress['level'] = target_level
    progress['job'] = job_id
    required = int(catalog.row('professions', job_id)['required_level'])
    progress['skills'] = catalog.learned(job_id, max(target_level, required), {})
    return progress


def _scale_gear(catalog, gear: list[dict], raw_level: int, effective_level: int) -> list[dict]:
    if raw_level == effective_level:
        return deepcopy(gear)
    delta = effective_level - raw_level
    ratio = (effective_level + 10) / max(1, raw_level + 10)
    templates = catalog.index.get('equipment_templates', {})
    result = []
    for item in gear:
        copied = deepcopy(item)
        template = templates.get(copied.get('template_id', ''))
        if not template:
            result.append(copied)
            continue
        item_level = max(1, min(99, int(copied.get('level', raw_level)) + delta))
        quality = copied.get('quality', 'white')
        base = equipment.base_stats(template, item_level, quality)
        stats = dict(base)
        for affix in copied.get('affixes') or []:
            stat_name, value = affix.get('stat'), affix.get('value')
            if not isinstance(stat_name, str) or isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            scaled_value = max(1, round(value * ratio)) if isinstance(value, int) else value
            stats[stat_name] = stats.get(stat_name, 0) + scaled_value
        copied['level'] = item_level
        copied['stats'] = stats
        result.append(copied)
    return result


def prepare_pair(left: tuple, right: tuple, rng) -> tuple[list[dict], list[dict], dict]:
    """Return arena-adjusted fighter snapshots, updated evidences, and rule metadata without mutating inputs."""
    raw_levels = [int(left[0]['level']), int(right[0]['level'])]
    eff_levels = list(soft_balance_levels(raw_levels[0], raw_levels[1]))
    entities: list[dict] = []
    evidences: list[dict] = []

    for index, side in enumerate((left, right)):
        base_entity, catalog, base_evidence = side
        raw_level, eff_level = raw_levels[index], eff_levels[index]
        evidence = deepcopy(base_evidence)
        job_id = evidence.get('job')
        role_label, hp_mult, mp_mult = arena_role(catalog, job_id)

        if job_id and job_id in catalog.index.get('professions', {}) and raw_level != eff_level and 'equipment' in evidence:
            progress = _replay_progress(catalog, job_id, eff_level)
            gear = _scale_gear(catalog, evidence.get('equipment') or [], raw_level, eff_level)
            stats = attributes.attributes(catalog, progress, gear)
            passives = attributes.passives(catalog, progress['skills'], gear)
            skills = progress['skills']
        else:
            stats = deepcopy(base_entity['stats'])
            passives = deepcopy(base_entity.get('passives') or [])
            skills = deepcopy(base_entity.get('skills') or {})
            gear = deepcopy(evidence.get('equipment') or [])

        stats['hp_max'] = max(1, math.floor(stats['hp_max'] * hp_mult))
        stats['mp_max'] = max(1, math.floor(stats['mp_max'] * mp_mult))
        entity = engine.fighter(stats, base_entity['name'], eff_level, skills=skills, passives=passives)
        entity['ignore_level_hit_penalty'] = True

        elixir = deepcopy(rng.choice(ARENA_ELIXIRS))
        entity['arena_potion'] = 1
        entity['arena_elixir'] = elixir
        entity['arena_elixir_used'] = False

        evidence['raw_level'] = raw_level
        evidence['level'] = eff_level
        evidence['stats'] = deepcopy(stats)
        evidence['skills'] = deepcopy(skills)
        evidence['passives'] = deepcopy(passives)
        if 'equipment' in evidence:
            evidence['equipment'] = gear
        evidence['arena_role'] = role_label
        evidence['hp_multiplier'] = hp_mult
        evidence['mp_multiplier'] = mp_mult
        evidence['supplies'] = [ARENA_POTION_NAME, elixir['name']]

        entities.append(entity)
        evidences.append(evidence)

    arena_meta = {
        'soft_level_compress': SOFT_LEVEL_COMPRESS,
        'level_hit_penalty': False,
        'momentum_start_round': MOMENTUM_START_ROUND,
        'momentum_step': MOMENTUM_STEP,
        'potion_ratio': ARENA_POTION_RATIO,
    }
    return entities, evidences, arena_meta


def apply_momentum(entities: list[dict], tick: int) -> list[dict]:
    """From round 12 onward, escalate damage taken by +5% per round (cap +100%) to ensure decisive finishes."""
    if tick < MOMENTUM_START_ROUND:
        return []
    vulnerability = round(min(MOMENTUM_CAP, (tick - MOMENTUM_START_ROUND + 1) * MOMENTUM_STEP), 4)
    for entity in entities:
        status(entity, {
            'code': 'modifier',
            'group': 'arena_momentum',
            'stat': 'damage_taken',
            'value': vulnerability,
            'name': '擂台决胜战意',
            'expires': tick + 1,
        })
    if tick == MOMENTUM_START_ROUND:
        return [{
            'actor': '擂台裁判',
            'action': '擂台决胜战意',
            'kind': 'arena_momentum',
            'summary': f'第 {MOMENTUM_START_ROUND} 回合起双方受创逐轮 +5%',
        }]
    return []


def trigger_supplies(entity: dict, tick: int, overtime: bool) -> list[dict]:
    """Auto-trigger fixed arena supplies before the fighter's action without consuming an action turn."""
    events: list[dict] = []
    hp_max = max(1, int(entity['stats']['hp_max']))
    hp_ratio = entity['hp'] / hp_max

    if not overtime and entity.get('arena_potion', 0) > 0 and hp_ratio < ARENA_POTION_THRESHOLD:
        entity['arena_potion'] -= 1
        before = entity['hp']
        restored = min(hp_max - before, max(1, math.floor(hp_max * ARENA_POTION_RATIO)))
        if restored > 0:
            entity['hp'] += restored
            events.append({
                'actor': entity['name'],
                'action': ARENA_POTION_NAME,
                'kind': 'potion',
                'healing': restored,
            })
            hp_ratio = entity['hp'] / hp_max

    elixir = entity.get('arena_elixir')
    if elixir and not entity.get('arena_elixir_used'):
        trigger = elixir['trigger']
        should_use = (
            (trigger == 'opening' and tick == 1)
            or (trigger == 'hp_below_65' and hp_ratio < 0.65)
            or (trigger == 'hp_below_70' and not overtime and hp_ratio < 0.70)
        )
        if should_use:
            entity['arena_elixir_used'] = True
            if 'states' in elixir:
                for st in elixir['states']:
                    status(entity, {**st, 'name': elixir['name'], 'expires': tick + int(st['duration'])})
            elif 'shield_ratio' in elixir:
                shield_amount = max(1, math.floor(hp_max * float(elixir['shield_ratio'])))
                status(entity, {
                    'code': 'shield',
                    'group': 'arena_elixir:aegis',
                    'stat': 'hp_max',
                    'value': float(elixir['shield_ratio']),
                    'name': elixir['name'],
                    'remaining': shield_amount,
                    'expires': tick + int(elixir['duration']),
                })
            elif 'hot_ratio' in elixir:
                status(entity, {
                    'code': 'hot',
                    'group': 'arena_elixir:regen',
                    'stat': 'hp_max',
                    'value': float(elixir['hot_ratio']),
                    'name': elixir['name'],
                    'raw': hp_max * float(elixir['hot_ratio']),
                    'remaining': int(elixir['duration']),
                    'next_tick': tick + 1,
                })
            events.append({
                'actor': entity['name'],
                'action': elixir['name'],
                'kind': 'elixir',
                'summary': elixir['summary'],
            })

    return events

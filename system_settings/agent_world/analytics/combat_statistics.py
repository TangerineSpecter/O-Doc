"""Read-only departure-cohort combat statistics, scoped to the authenticated owner."""
from ..combat.models import CombatCatalog, CombatFact, Exploration, CombatProfile
from ..combat.analytics_eligibility import finished_explorations
from .combat_kills import load_combat_kills

OPEN = {'preparing', 'active', 'paused', 'settling'}

JOB_NAMES = {
    'job.novice': '新手', 'job.warrior': '战士', 'job.mage': '法师', 'job.ranger': '游侠', 'job.priest': '牧师',
    'job.swordsman': '剑士', 'job.guardian': '守卫', 'job.elementalist': '元素师', 'job.occultist': '秘术师',
    'job.archer': '弓手', 'job.assassin': '刺客', 'job.cleric': '祭司', 'job.naturalist': '自然使',
    'job.swordmaster': '剑圣', 'job.spellblade': '魔剑士', 'job.paladin': '圣骑士', 'job.berserker': '狂战士',
    'job.pyromancer': '炎术师', 'job.cryomancer': '冰术师', 'job.warlock': '咒术师', 'job.summoner': '召唤师',
    'job.sharpshooter': '神射手', 'job.hunter': '猎人', 'job.shadowdancer': '影舞者', 'job.trickster': '诡术师',
    'job.highpriest': '神官', 'job.inquisitor': '审判者', 'job.druid': '德鲁伊', 'job.warden': '守望者',
    'job.bard': '吟游诗人', 'job.musician': '乐师', 'job.cursesinger': '咒歌者',
    'job.battleconductor': '战歌指挥', 'job.requiemsinger': '镇魂歌者',
    'job.virtuoso': '琴圣', 'job.sonomancer': '魔音术士',
}


def count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def job_level(progression):
    """战斗职业等级来自推进快照；缺失或非法时返回 None，由前端隐藏等级而不伪造 1 级。"""
    value = (progression or {}).get('level')
    return value if type(value) is int and 1 <= value <= 99 else None


def current_jobs(residents):
    """Small current-profile projection; historical ranges show today's job and level."""
    profiles = list(CombatProfile.objects.filter(pk__in=residents).values_list(
        'id', 'catalog_id', 'progression__job', 'progression__level'))
    catalogs = {pk: {row['id']: row['name'] for row in professions or []
                     if isinstance(row, dict) and row.get('id') and row.get('name')}
                for pk, professions in CombatCatalog.objects.filter(pk__in={p[1] for p in profiles})
                    .values_list('pk', 'tables__professions')}
    return {pk: {'job': job, 'jobName': catalogs.get(catalog, {}).get(job) or JOB_NAMES.get(job, job),
                 'jobLevel': job_level({'level': level})} for pk, catalog, job, level in profiles if job}


def aggregate_combat(residents, runs, kills, finished_ids, *, contributions=False, archived_entries=()):
    profiles = {p.pk: p for p in CombatProfile.objects.filter(pk__in=residents.keys()).only(
        'id', 'catalog_id', 'progression')}
    catalog_ids = {p.catalog_id for p in profiles.values()} | {run.catalog_id for run in runs}
    catalogs = {}
    for catalog in CombatCatalog.objects.filter(pk__in=catalog_ids):
        tables = catalog.tables if isinstance(catalog.tables, dict) else {}
        catalogs[catalog.pk] = {item['id']: item['name'] for item in tables.get('professions', [])
                                if isinstance(item, dict) and item.get('id') and item.get('name')}

    def job_name(catalog_id, job_id):
        return catalogs.get(catalog_id, {}).get(job_id) or JOB_NAMES.get(job_id, job_id)

    rows = {}
    for actor, resident in residents.items():
        profile = profiles.get(actor)
        progression = profile.progression if profile and profile.progression else None
        job_id = progression.get('job', 'job.novice') if progression else None
        name = job_name(profile.catalog_id, job_id) if job_id else None
        rows[actor] = {
            **resident,
            'professionName': resident.get('professionName'),
            'job': job_id,
            'jobName': name,
            'jobLevel': job_level(progression) if progression else None,
            'explorations': 0, 'settled': 0, 'completed': 0,
            'ongoing': 0, 'fallen': 0, 'recalled': 0, 'exhausted': 0, 'otherEnded': 0,
            'kills': 0, 'bossKills': 0, 'experience': 0, 'elapsedSeconds': 0,
            'longestSeconds': 0, 'energy': 0, 'potions': 0, 'monsters': {}, 'destinations': set(),
        }
    seen = set()
    for run in runs:
        row = rows.get(run.actor_id)
        if row is None or run.pk in seen:
            continue
        if run.pk not in finished_ids:
            if run.status in OPEN:
                row['ongoing'] += 1
            continue
        if not row.get('jobName'):
            snap_progression = run.snapshot.get('progression') or {}
            snap_job = snap_progression.get('job')
            if snap_job:
                row['job'] = snap_job
                row['jobName'] = job_name(run.catalog_id, snap_job)
                if row.get('jobLevel') is None:
                    row['jobLevel'] = job_level(snap_progression)
        seen.add(run.pk)
        row['explorations'] += 1
        row['settled'] += 1
        row[run.status if run.status in ('completed', 'fallen', 'recalled', 'exhausted') else 'otherEnded'] += 1
        result = run.result or {}
        row['kills'] += count(result.get('kills'))
        row['experience'] += count(result.get('experience'))
        elapsed = count(run.elapsed_seconds)
        row['elapsedSeconds'] += elapsed
        row['longestSeconds'] = max(row['longestSeconds'], elapsed)
        row['energy'] += count(result.get('energy'))
        row['potions'] += sum(count(amount) for amount in (result.get('potions_used') or {}).values())
        row['potions'] += sum(count(amount) for amount in (result.get('elixirs_used') or {}).values())
        destination = (run.snapshot.get('plan') or {}).get('dungeon_id')
        if destination:
            row['destinations'].add(destination)
    seen_kills = set()
    for kill in kills:
        row = rows.get(kill.actor_id)
        key = (kill.actor_id, kill.exploration_id, kill.identity)
        if row is None or kill.exploration_id not in seen or key in seen_kills:
            continue
        seen_kills.add(key)
        monster = kill.monster
        key = monster.get('id') or 'unknown'
        detail = row['monsters'].setdefault(key, {'id': key, 'name': monster.get('name') or '未记录魔物', 'kills': 0, 'highestLevel': 0})
        detail['kills'] += kill.count
        detail['highestLevel'] = max(detail['highestLevel'], count(monster.get('level')))
        row['bossKills'] += kill.count if monster.get('rank') == 'boss' else 0
    for actor, _day_str, entry in archived_entries or ():
        row = rows.get(actor)
        combat_data = entry.get('combat') if isinstance(entry, dict) else None
        if row is None or not isinstance(combat_data, dict):
            continue
        for key in ('explorations', 'settled', 'completed', 'fallen', 'recalled', 'exhausted', 'otherEnded',
                    'kills', 'bossKills', 'experience', 'elapsedSeconds', 'energy', 'potions'):
            row[key] += count(combat_data.get(key))
        row['longestSeconds'] = max(row['longestSeconds'], count(combat_data.get('longestSeconds')))
        row['destinations'].update(d for d in (combat_data.get('destinations') or ()) if isinstance(d, str) and d)
        for mid, src in (combat_data.get('monsters') or {}).items():
            if not isinstance(src, dict):
                continue
            detail = row['monsters'].setdefault(mid, {
                'id': src.get('id') or mid,
                'name': src.get('name') or '未记录魔物',
                'kills': 0,
                'highestLevel': 0,
            })
            detail['kills'] += count(src.get('kills'))
            detail['highestLevel'] = max(detail['highestLevel'], count(src.get('highestLevel')))
    if contributions:
        return {actor: {**row, 'destinations': sorted(row['destinations'])} for actor, row in rows.items()}
    return finish_combat(rows)


def finish_combat(rows):
    for row in rows.values():
        row['successRate'] = round(100 * row['completed'] / row['settled'], 1) if row['settled'] else None
        row['averageSeconds'] = round(row['elapsedSeconds'] / row['explorations']) if row['explorations'] else 0
        row['killsPerHour'] = round(row['kills'] * 3600 / row['elapsedSeconds'], 1) if row['elapsedSeconds'] else None
        row['destinations'] = len(row['destinations'])
        row['monsters'] = sorted(row['monsters'].values(), key=lambda item: (-item['kills'], item['id']))
        row['unclassifiedKills'] = max(0, row['kills'] - sum(item['kills'] for item in row['monsters']))
    return sorted(rows.values(), key=lambda row: (-row['kills'], -row['bossKills'], -row['experience'], row['id']))


def load_combat_statistics(owner, start, end, residents, *, include_daily=False, departure_ids=None,
                           finished_departure_ids=None, contributions=False):
    # Missing departure dates are unknown; creation time is not a substitute.
    ids = (set(CombatFact.objects.filter(owner_id=owner, actor_id__in=residents, kind='depart',
        created_at__gte=start, created_at__lt=end).values_list('exploration_id', flat=True))
        if departure_ids is None else set(departure_ids))
    runs = list(Exploration.objects.filter(owner_id=owner, actor_id__in=residents, pk__in=ids).only(
        'id', 'actor_id', 'catalog_id', 'status', 'snapshot', 'result', 'elapsed_seconds'))
    finished_ids = (set(finished_explorations(Exploration.objects.filter(
        actor_id__in=residents, pk__in=ids), owner).values_list('pk', flat=True))
        if finished_departure_ids is None else set(finished_departure_ids))
    kills = load_combat_kills(owner, exploration_ids=finished_ids, actor_ids=residents,
                              include_daily=include_daily)
    from ..combat.archive_days import archived_combat_days
    archived_entries = list(archived_combat_days(owner, start, end, actor_ids=residents.keys()))
    return aggregate_combat(
        residents, runs, kills, finished_ids,
        contributions=contributions, archived_entries=archived_entries,
    )

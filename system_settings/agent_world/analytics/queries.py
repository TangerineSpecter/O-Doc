"""Load bounded business facts and account-visible stable resident identities."""
from dataclasses import dataclass, field
from datetime import date, datetime, time
from types import SimpleNamespace
from django.db.models import Exists, OuterRef, Q
from article.access import get_visible_anthology_queryset
from article.models import Article
from system_settings.models import Agent, AgentActivity, AgentRunRecord
from ..daily_feed import _actor_scope
from ..life_models import LifeProfile
from ..farm_models import AgentFarm, FarmOperation
from ..cooking_models import CookingSkill, CookingOperation
from ..travel_models import TravelJourney
from ..market_models import MarketTransaction
from ..investment_models import InvestmentTrade, InvestmentAccount
from ..social_models import Moment, MomentComment, MomentLike
from ..combat.models import CombatFact, CombatIntegrity, Exploration, CombatProfile
from ..combat.explorations import TERMINAL
from ..combat.analytics_eligibility import finished_explorations
from .combat_kills import load_combat_kills
from ..models import WorldLedger
from ..fishing.models import FishingProfile, FishingTrip
from ..fishing.archive_projection import archived_days
from ..life_time import SHANGHAI, storage_time
from ..lottery_models import LotteryTicket


def resident_id(value):
    # Legacy name-based identities cannot be assigned to today's same-name resident.
    return value[9:] if str(value).startswith('agent-id:') else ''


@dataclass(frozen=True)
class Event:
    key: str
    actor: str
    at: object
    category: str
    peer: str = ''
    peer_name: str = ''
    name: str = ''
    count: int = 1
    priority: int = 1


@dataclass
class Facts:
    residents: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    ledger: list = field(default_factory=list)
    harvests: list = field(default_factory=list)
    collections: list = field(default_factory=list)
    journeys: list = field(default_factory=list)
    explorations: list = field(default_factory=list)
    wins: list = field(default_factory=list)
    archived_wins: dict = field(default_factory=dict)
    departure_ids: set = field(default_factory=set)
    finished_departure_ids: set = field(default_factory=set)
    unknown: set = field(default_factory=set)


def _base_resident_ids(owner):
    actors = _actor_scope(owner)
    # Unassigned global residents remain visible, as in the residents sidebar; assets owned by another account do not.
    foreign = set()
    for model in (LifeProfile, AgentFarm, CookingSkill, InvestmentAccount, CombatProfile, FishingProfile):
        foreign.update(model.objects.exclude(owner_id=owner).values_list('id', flat=True))
    actors.update(Agent.objects.exclude(pk__in=foreign).values_list('id', flat=True))
    actors.update(CookingSkill.objects.filter(owner_id=owner).values_list('id', flat=True))
    actors.update(FishingProfile.objects.filter(owner_id=owner).values_list('id', flat=True))
    for model in (CookingOperation, InvestmentTrade, MarketTransaction, Exploration):
        actors.update(model.objects.filter(owner_id=owner).order_by().values_list('actor_id', flat=True).distinct())
    return actors


def active_market_transaction_ids(owner):
    """Return transaction IDs belonging to still-open market sessions."""
    return set(
        MarketTransaction.objects.filter(owner_id=owner, session__status='active')
        .values_list('pk', flat=True)
    )


def _identity_sort_key(actor, name='', avatar=''):
    return (actor or '', not bool(name), name or '', not bool(avatar), avatar or '')


def load_facts(request, owner, start, end, actor='', *, include_daily=False, timing=None, combat_errors=None, article_archive=None):
    selected_actor = actor  # Identity-discovery loops below also use the name ``actor``.
    facts = Facts()
    actors = _base_resident_ids(owner)
    actors.update(CombatFact.objects.filter(owner_id=owner).order_by().values_list(
        'actor_id', flat=True).distinct())

    def remember(actor, name='', avatar=''):
        if actor:
            actors.add(actor)
            facts.residents.setdefault(actor, {'id': actor, 'name': name or '历史居民', 'avatar': avatar, 'departed': True, 'professionName': None})
            if name and facts.residents[actor]['name'] == '历史居民':
                facts.residents[actor]['name'] = name
            if avatar and not facts.residents[actor]['avatar']:
                facts.residents[actor]['avatar'] = avatar

    # Identity lookup is independent of the selected date window, so old residents remain selectable.
    for model, key, name in ((AgentFarm, 'id', 'actor_name'), (CookingSkill, 'id', 'actor_name'),
                             (TravelJourney, 'actor_id', None), (Exploration, 'actor_id', 'actor_name'),
                             (FishingTrip, 'actor_id', 'actor_name'), (LotteryTicket, 'actor_id', 'actor_name')):
        fields = [key, name] if name else [key, 'snapshot__agent_name']
        candidates = sorted(
            model.objects.filter(owner_id=owner).order_by().values_list(*fields).distinct(),
            key=lambda row: _identity_sort_key(row[0], row[1] or ''),
        )
        for actor, value in candidates:
            remember(actor, value or '')
    moment_identities = sorted(
        Moment.objects.filter(owner_id=owner).order_by().values_list(
            'actor_id', 'identity__name', 'identity__avatar').distinct(),
        key=lambda row: _identity_sort_key(row[0], row[1] or '', row[2] or ''),
    )
    for actor, name, avatar in moment_identities:
        remember(resident_id(actor), name or '', avatar or '')
    owned_activities = AgentActivity.objects.filter(metadata__owner_id=owner)
    for model in (MomentComment, MomentLike):
        social_identities = sorted(
            model.objects.filter(moment__owner_id=owner).order_by().values_list(
                'actor_id', 'identity__name', 'identity__avatar').distinct(),
            key=lambda row: _identity_sort_key(row[0], row[1] or '', row[2] or ''),
        )
        for actor, name, avatar in social_identities:
            remember(resident_id(actor), name or '', avatar or '')
    activity_identities = sorted(
        owned_activities.order_by().values_list(
            'agent_id', 'metadata__agentSnapshot__id', 'metadata__agentSnapshot__name',
            'metadata__agentSnapshot__avatar').distinct(),
        key=lambda row: _identity_sort_key(row[0] or row[1] or '', row[2] or '', row[3] or ''),
    )
    for actor, snap_id, name, avatar in activity_identities:
        remember(actor or snap_id or '', name or '', avatar or '')
    for actor in sorted(actors):
        remember(actor)
    for agent in Agent.objects.filter(pk__in=actors).select_related('profession').only(
            'id', 'name', 'avatar', 'archived_at', 'profession__name'):
        facts.residents[agent.pk] = {
            'id': agent.pk,
            'name': agent.name,
            'avatar': agent.avatar or '',
            'departed': agent.archived,
            'archived': agent.archived,
            'professionName': agent.profession.name if agent.profession else None,
        }

    def window(query, time='created_at'):
        return query.filter(**{time+'__gte': start, time+'__lt': end})

    def add(key, actor, at, category, name='', peer='', peer_name='', *, priority=1, count=1):
        # External senders may contribute received interactions, never resident activity totals.
        facts.events.append(Event(key, actor, at, category, peer, peer_name, name, count=count, priority=priority))

    visible = tuple(get_visible_anthology_queryset(request).values_list('coll_id', flat=True))
    article_identities = sorted(
        Article.objects.filter(coll_id__in=visible, agent_post_author_id__in=actors).order_by().values_list(
            'agent_post_author_id', 'agent_post_creator_name', 'agent_post_creator_avatar').distinct(),
        key=lambda row: _identity_sort_key(row[0], row[1] or '', row[2] or ''),
    )
    for actor, name, avatar in article_identities:
        remember(actor, name or '', avatar or '')
    for model in (CookingOperation, MarketTransaction, InvestmentTrade):
        op_identities = sorted(
            model.objects.filter(owner_id=owner).order_by().values_list('actor_id', 'actor_name').distinct(),
            key=lambda row: _identity_sort_key(row[0], row[1] or ''),
        )
        for actor, name in op_identities:
            remember(actor, name or '')
    relevant_actors = ({selected_actor} & actors) if selected_actor else actors
    if timing is not None:
        timing.mark('residents')
    activities = list(window(AgentActivity.objects.filter(status='success', artifact_coll_id__in=visible)
                        .exclude(action__startswith='social_').exclude(activity_type='work'), 'occurred_at').only(
        'id', 'event_key', 'activity_type', 'agent_id', 'metadata', 'artifact_id', 'artifact_article_id',
        'occurred_at', 'counterpart_id', 'counterpart_type', 'counterpart_name').order_by('occurred_at', 'id'))
    from .articles import article_events
    article_events(visible, actors, start, end, activities, lambda *args: add(*args, priority=0), article_archive)
    for row in activities:
        actor = row.agent_id or row.metadata.get('agentSnapshot', {}).get('id', '')
        if row.activity_type not in ('publication', 'interaction'):
            continue
        if actor not in actors and resident_id(row.counterpart_id) not in actors:
            continue
        category = 'publication' if row.activity_type == 'publication' else 'social'
        key = 'publication:'+row.artifact_id if category == 'publication' and row.artifact_id else row.event_key
        add(key, actor, row.occurred_at, category, peer=resident_id(row.counterpart_id) or row.counterpart_id,
            peer_name=row.counterpart_name)
        if row.counterpart_type == 'agent' and row.counterpart_id.startswith('agent:'):
            facts.unknown.add('部分旧文章互动使用名称身份，无法确定接收居民；未按同名居民补算。')

    for row in window(Moment.objects.filter(owner_id=owner, is_valid=True)).only('id', 'actor_id', 'created_at'):
        actor = resident_id(row.actor_id)
        if actor:
            add('moment:'+row.pk, actor, row.created_at, 'publication')
    comments = window(MomentComment.objects.filter(moment__owner_id=owner, is_valid=True)).select_related('moment').only(
        'id', 'actor_id', 'created_at', 'reply_to_actor_id', 'moment_id', 'moment__actor_id', 'moment__identity')
    for row in comments.order_by('created_at', 'pk'):
        peer = row.reply_to_actor_id or row.moment.actor_id
        add('moment-comment:'+row.pk, resident_id(row.actor_id) or row.actor_id, row.created_at, 'social',
            peer=resident_id(peer) or peer, peer_name=row.moment.identity.get('name', '') if not row.reply_to_actor_id else '')
    # Likes store their latest state/time, rather than an immutable first-like timestamp.
    for row in window(MomentLike.objects.filter(moment__owner_id=owner, is_valid=True), 'updated_at').select_related('moment').only(
            'id', 'actor_id', 'updated_at', 'moment_id', 'moment__actor_id', 'moment__identity').order_by('updated_at', 'pk'):
        add('moment-like:'+row.pk, resident_id(row.actor_id) or row.actor_id, row.updated_at, 'social',
            peer=resident_id(row.moment.actor_id) or row.moment.actor_id, peer_name=row.moment.identity.get('name', ''))
    facts.unknown.add('朋友圈点赞按保留的有效状态及更新时间统计，已撤销的点赞不计入。')
    facts.unknown.add('评分按现存评分记录计一次，不还原每次改分；未保存稳定任务类型的旧工作不补算。')
    if timing is not None:
        timing.mark('social')

    # Dedicated world tasks already have business facts. Only completed custom work is counted here.
    runs = window(AgentRunRecord.objects.filter(task__task_kind='custom', status='success'), 'started_at').only(
        'id', 'agent_id', 'agent_runs', 'agent_name', 'started_at')
    for row in runs:
        ids = {row.agent_id} if row.agent_id in actors else set()
        ids.update(run.get('agent') for run in (row.agent_runs or []) if isinstance(run, dict) and run.get('agent') in actors)
        for actor in ids:
            add('work:'+row.pk+':'+actor, actor, row.started_at, 'work', row.agent_name)

    # A farm's state can be large and is shared by all of its operations; the
    # report only needs the name, not another copy of that JSON on every row.
    farm_operations = window(FarmOperation.objects.filter(farm__owner_id=owner, farm_id__in=relevant_actors)).select_related('farm').only(
        'id', 'farm_id', 'created_at', 'operation', 'result', 'farm__id', 'farm__actor_name')
    for row in farm_operations:
        if row.result.get('success') is False or row.result.get('error'):
            continue
        add('farm:'+row.pk, row.farm_id, row.created_at, 'farm', row.farm.actor_name)
        if row.operation.get('kind') == 'harvest': facts.harvests.append(row.farm_id)
        if row.operation.get('kind') == 'collect': facts.collections.append(row.farm_id)
    for model, category in ((CookingOperation, 'cooking'), (MarketTransaction, 'market'), (InvestmentTrade, 'investment')):
        query = model.objects.filter(owner_id=owner, actor_id__in=relevant_actors)
        if model is MarketTransaction:
            query = query.exclude(session__status='active')
        for row in window(query).only('id', 'actor_id', 'actor_name', 'created_at', 'result'):
            if row.result.get('success') is False or row.result.get('error'):
                continue
            add(category+':'+row.pk, row.actor_id, row.created_at, category, row.actor_name)
    for row in window(TravelJourney.objects.filter(owner_id=owner, actor_id__in=relevant_actors, status='completed'), 'departed_at').only(
            'id', 'actor_id', 'departed_at'):
        add('travel:'+row.pk, row.actor_id, row.departed_at, 'travel')
    for row in window(FishingTrip.objects.filter(owner_id=owner, actor_id__in=relevant_actors, ended_at__isnull=False), 'departed_at').only('id', 'actor_id', 'departed_at'):
        add('fishing:'+row.pk, row.actor_id, row.departed_at, 'fishing')
    for actor, day, counters in archived_days(owner, start, end):
        if actor in relevant_actors and counters['trips']:
            at = storage_time(datetime.combine(date.fromisoformat(day), time.min, SHANGHAI))
            add(f'fishing:archive:{actor}:{day}', actor, at, 'fishing', count=counters['trips'])
    for row in window(LotteryTicket.objects.filter(owner_id=owner, round__owner_id=owner,
                                                    actor_id__in=relevant_actors)).only('purchase_key', 'actor_id', 'created_at'):
        add('lottery:'+row.purchase_key+':'+row.actor_id, row.actor_id, row.created_at, 'lottery')
    facts.journeys = list(window(TravelJourney.objects.filter(owner_id=owner, actor_id__in=relevant_actors,
                                                            status='completed'), 'returned_at').only('id', 'actor_id', 'destination_id'))
    if TravelJourney.objects.filter(owner_id=owner, actor_id__in=relevant_actors, status='completed', returned_at__isnull=True).exists():
        facts.unknown.add('部分旧旅行未记录返程时间，未计入区间完成成果。')
    if timing is not None:
        timing.mark('life')
    # Only a retained departure fact establishes the actual departure date.
    departures = {}
    departure_facts = window(CombatFact.objects.filter(owner_id=owner, actor_id__in=relevant_actors, kind='depart'))
    for row in departure_facts.only('exploration_id', 'actor_id', 'created_at').iterator():
        identity = str(row.exploration_id)
        if row.actor_id in facts.residents:
            departures.setdefault(identity, {})[row.actor_id] = row
            facts.departure_ids.add(identity)
    finished_departures = set(finished_explorations(
        Exploration.objects.filter(actor_id__in=relevant_actors, pk__in=departures), owner
    ).values_list('pk', 'actor_id'))
    for identity, actors_by_run in departures.items():
        for actor_id, row in actors_by_run.items():
            if (identity, actor_id) in finished_departures:
                facts.finished_departure_ids.add(identity)
                add('exploration:'+identity, actor_id, row.created_at, 'exploration')
    departure_for_run = CombatFact.objects.filter(owner_id=owner, kind='depart', actor_id=OuterRef('actor_id'),
                                                   exploration_id=OuterRef('pk'))
    unknown_departure = (finished_explorations(Exploration.objects.filter(
        actor_id__in=relevant_actors, created_at__lt=end, ended_at__gte=start).exclude(status='failed'), owner)
        .alias(has_departure=Exists(departure_for_run))
        .filter(has_departure=False).exists())
    terminal_runs = (Exploration.objects.filter(owner_id=owner, actor_id__in=relevant_actors,
        status__in=TERMINAL, created_at__lt=end).exclude(status='failed')
        .filter(Q(ended_at__gte=start) | Q(ended_at__isnull=True)))
    if terminal_runs.exclude(pk__in=finished_explorations(terminal_runs, owner).values('pk')).exists():
        facts.unknown.add('部分探索缺少结束时间或组队尚未全部结束，暂不计入战斗统计。')
    archived_history = CombatIntegrity.objects.filter(owner_id=owner, pk__in=relevant_actors, archive_sequence__gt=0).exists()
    if unknown_departure or archived_history:
        facts.unknown.add('部分历史冒险可能缺少真实出发时间；缺失出发事实的探索未计入出发批次。')
    facts.explorations = list(window(finished_explorations(
        Exploration.objects.filter(actor_id__in=relevant_actors), owner), 'ended_at').only('id', 'actor_id'))
    from ..combat.archive_days import archived_combat_days
    for actor_id, day_str, entry in archived_combat_days(owner, start, end, actor_ids=relevant_actors):
        dep_count = int(entry.get('departures') or 0)
        if dep_count:
            at = storage_time(datetime.combine(date.fromisoformat(day_str), time.min, SHANGHAI))
            add(f'exploration:archive:{actor_id}:{day_str}', actor_id, at, 'exploration', count=dep_count)
        ended_count = int(entry.get('ended') or 0)
        if ended_count:
            facts.explorations.extend(SimpleNamespace(actor_id=actor_id) for _ in range(ended_count))
        win_count = int(entry.get('wins') or 0)
        if win_count:
            facts.archived_wins[actor_id] = facts.archived_wins.get(actor_id, 0) + win_count
        team_win_count = int(entry.get('teamWins') or 0)
        if team_win_count:
            facts.archived_wins[''] = facts.archived_wins.get('', 0) + team_win_count
    from .archived_combat import InvalidCombatStatisticsSource
    def occurrence_kills(ids):
        return list(load_combat_kills(owner, actor_ids=ids, start=start, end=end,
                                      include_daily=include_daily, include_monster=False))
    try:
        facts.wins = occurrence_kills(relevant_actors)
    except InvalidCombatStatisticsSource:
        if combat_errors is None:
            raise
        for resident in relevant_actors:
            try:
                facts.wins.extend(occurrence_kills([resident]))
            except InvalidCombatStatisticsSource:
                combat_errors[resident] = 'invalid_combat_statistics_source'
    if timing is not None:
        timing.mark('combat_world')
    facts.ledger = list(window(WorldLedger.objects.filter(agent_id__in=relevant_actors).exclude(kind='opening').exclude(amount=0)))
    active_market_txs = active_market_transaction_ids(owner)
    if active_market_txs:
        facts.ledger = [
            entry for entry in facts.ledger
            if not (isinstance(entry.snapshot, dict) and entry.snapshot.get('market_transaction_id') in active_market_txs)
        ]
    from ..market_finance import classify_market_ledger_entries
    classify_market_ledger_entries(facts.ledger, owner)
    from ..investment_finance import settle_investment_entries
    facts.ledger = settle_investment_entries(facts.ledger, owner, facts.unknown)
    if timing is not None:
        timing.mark('ledger')
    return facts


def is_visible_resident(owner, actor_id: str) -> bool:
    """Short-circuit membership check matching visible_resident_ids(owner)."""
    if not actor_id:
        return False
    if actor_id in _actor_scope(owner):
        return True
    for model in (CookingSkill, FishingProfile):
        if model.objects.filter(pk=actor_id, owner_id=owner).exists():
            return True
    if not any(model.objects.filter(pk=actor_id).exclude(owner_id=owner).exists()
               for model in (LifeProfile, AgentFarm, CookingSkill, InvestmentAccount, CombatProfile, FishingProfile)):
        if Agent.objects.filter(pk=actor_id).exists():
            return True
    for model in (CookingOperation, InvestmentTrade, MarketTransaction, Exploration, CombatFact, FishingTrip, LotteryTicket):
        if model.objects.filter(owner_id=owner, actor_id=actor_id).exists():
            return True
    prefixed = 'agent-id:' + actor_id
    if Moment.objects.filter(owner_id=owner, actor_id=prefixed).exists():
        return True
    for model in (MomentComment, MomentLike):
        if model.objects.filter(moment__owner_id=owner, actor_id=prefixed).exists():
            return True
    activities = AgentActivity.objects.filter(metadata__owner_id=owner)
    if activities.filter(agent_id=actor_id).exists():
        return True
    return activities.filter(
        Q(agent_id__isnull=True) | Q(agent_id=''),
        metadata__agentSnapshot__id=actor_id,
    ).exists()


def visible_resident_ids(owner):
    """Return the same account-visible resident identities used by analytics."""
    actors = _base_resident_ids(owner)
    for model, field in ((FishingTrip, 'actor_id'), (LotteryTicket, 'actor_id')):
        actors.update(model.objects.filter(owner_id=owner).order_by().values_list(field, flat=True).distinct())
    actors.update(filter(None, (resident_id(value) for value in
        Moment.objects.filter(owner_id=owner).order_by().values_list('actor_id', flat=True).distinct())))
    for model in (MomentComment, MomentLike):
        actors.update(filter(None, (resident_id(value) for value in
            model.objects.filter(moment__owner_id=owner).order_by().values_list('actor_id', flat=True).distinct())))

    activities = AgentActivity.objects.filter(metadata__owner_id=owner).order_by()
    actors.update(activities.exclude(agent_id__isnull=True).exclude(agent_id='').values_list('agent_id', flat=True).distinct())
    actors.update(filter(None, activities.filter(agent_id__isnull=True).values_list(
        'metadata__agentSnapshot__id', flat=True).distinct()))
    actors.update(filter(None, activities.filter(agent_id='').values_list(
        'metadata__agentSnapshot__id', flat=True).distinct()))
    return actors

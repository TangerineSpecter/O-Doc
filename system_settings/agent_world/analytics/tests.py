from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, SimpleTestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from anthology.models import Anthology
from article.models import Article, ArticlePostComment, ArticleAnnotation, ArticleAnnotationComment
from system_settings.models import Agent, AgentActivity, AgentTask, AgentRunRecord
from ..life_models import LifeProfile
from ..life_time import SHANGHAI, storage_time
from ..models import WorldLedger
from ..farm_models import AgentFarm, FarmOperation
from ..travel_models import TravelJourney
from ..social_models import Moment, MomentComment
from ..combat.models import CombatCatalog, CombatFact, CombatEncounter, CombatProfile, Exploration
from ..investment_models import InvestmentDecision, InvestmentTrade
from .views import AnalyticsParams


class RangeTests(SimpleTestCase):
    def test_validation(self):
        for start, end, expected in [('2026-01-01', '2027-01-01', True), ('2026-01-01', '2027-01-02', False),
                                      ('2026-02-02', '2026-02-01', False), ('bad', '2026-01-01', False),
                                      ('9999-12-31', '9999-12-31', False)]:
            with self.subTest(start=start, end=end):
                self.assertEqual(AnalyticsParams(data={'start_date': start, 'end_date': end}).is_valid(), expected)


class AnalyticsTests(TestCase):
    def setUp(self):
        # These assertions exercise the underlying source queries and legacy
        # report contract. PostgreSQL archive/API parity is covered separately.
        self.enterContext(patch('system_settings.agent_world.analytics.views.AnalyticsView.uses_daily_archive', return_value=False))
        self.user = User.objects.create_superuser('admin', password='test')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.a = Agent.objects.create(name='居民甲')
        self.b = Agent.objects.create(name='居民乙')
        for agent in (self.a, self.b): LifeProfile.objects.create(pk=agent.pk, owner_id='admin')
        self.at = storage_time(datetime(2026, 10, 1, 12, tzinfo=SHANGHAI))
        self.coll = Anthology.objects.create(title='居民作品', type='agent', user_id='admin')
        self.post = Article.objects.create(title='作品', content='测试', coll_id=self.coll.pk,
            agent_post_author_id=self.a.pk, agent_post_creator_name=self.a.name, created_at=self.at)

    def fetch(self, actor='', **params):
        response = self.client.get('/api/settings/agent-world/analytics/', {
            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': actor, **params})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def activity(self, **values):
        return AgentActivity.objects.create(event_key=values.pop('event_key', 'event'), agent=self.a,
            title='活动', occurred_at=self.at, artifact_coll_id=self.coll.pk, **values)

    def test_server_timing_and_slow_log_contain_only_stage_durations(self):
        request_id = 'a' * 32
        with patch('system_settings.agent_world.analytics.views.SLOW_ANALYTICS_MS', 0), self.assertLogs(
                'system_settings.agent_world.analytics.views', level='WARNING') as logged:
            response = self.client.get('/api/settings/agent-world/analytics/', {
                'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk,
            }, HTTP_X_REQUEST_ID=request_id)
        self.assertEqual(response.status_code, 200)
        header = response.headers['Server-Timing']
        for stage in ('setup', 'residents', 'social', 'life', 'combat_world', 'ledger',
                      'fishing', 'aggregate', 'lottery', 'combat_comparison', 'finish', 'total'):
            self.assertRegex(header, rf'(?:^|, ){stage};dur=\d+\.\d{{2}}(?:,|$)')
        self.assertNotIn(str(self.a.pk), header)
        self.assertIn(f'request_id={request_id}', logged.output[0])
        self.assertIn(header, logged.output[0])
        self.assertNotIn(str(self.a.pk), logged.output[0])

    def test_postgresql_kill_receipt_query_can_use_partial_index(self):
        if connection.vendor != 'postgresql':
            self.skipTest('击杀回执部分索引仅在 PostgreSQL 创建')
        CombatFact.objects.bulk_create([CombatFact(
            pk=f'index-fact-{number}', owner_id='admin', actor_id=self.a.pk,
            sequence=number+1, kind='round', digest='fixture',
            payload={'shared_event_id': f'event-{number}',
                     'events': [{'kind': 'kill'}] if number == 0 else []}) for number in range(300)])
        query = CombatFact.objects.filter(owner_id='admin', kind='round',
            payload__contains={'events': [{'kind': 'kill'}]}).order_by().values_list('pk', flat=True)
        with connection.cursor() as cursor:
            cursor.execute('ANALYZE system_settings_combatfact')
            cursor.execute('SET LOCAL enable_seqscan = off')
        self.assertIn('odoc_combat_kill_owner_event', query.explain())
        self.assertEqual(list(query), ['index-fact-0'])

    def test_ledger_endpoint_returns_visible_resident_entries(self):
        WorldLedger.objects.create(pk='ledger-detail', agent_id=self.a.pk, kind='income',
                                   amount=Decimal('12.50'), created_at=self.at)
        response = self.client.get('/api/settings/agent-world/analytics/ledger/', {
            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk,
        })
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data['data']['items']), 1)
        self.assertEqual(response.data['data']['items'][0]['id'], 'ledger-detail')

    def test_publication_dedup_and_failed_events(self):
        self.activity(activity_type='publication', artifact_kind='agentPost', artifact_id=self.post.pk, artifact_article_id=self.post.pk)
        self.activity(event_key='duplicate', activity_type='publication', artifact_kind='agentPost', artifact_id=self.post.pk)
        self.activity(event_key='failed', activity_type='publication', status='failed', artifact_id='failed')
        result = self.fetch()
        self.assertEqual(result['overview']['publications'], 1)
        self.assertEqual(sum(day['behaviors'] for day in result['daily']), 1)
        self.assertEqual(result['daily'][1]['behaviors'], 0)
        self.assertEqual(result, self.fetch())

    def test_native_received_and_legacy_name_not_rebound(self):
        comment = ArticlePostComment.objects.create(article=self.post, content='回复', creator_id='agent:居民乙', actor_agent_id=self.b.pk)
        ArticlePostComment.objects.filter(pk=comment.pk).update(created_at=self.at)
        self.activity(event_key='comment:'+comment.pk, activity_type='interaction', action='comment',
            artifact_kind='articleComment', artifact_id=comment.pk, artifact_article_id=self.post.pk,
            counterpart_id='agent:居民甲', counterpart_type='agent')
        result = self.fetch(self.a.pk)
        self.assertEqual(result['overview']['received'], 1)
        self.assertEqual(self.fetch(self.b.pk)['overview']['interactions'], 1)
        self.assertEqual(result['peers'][0]['id'], self.b.pk)

    def test_user_interaction_received_without_resident_activity(self):
        row = ArticlePostComment.objects.create(article=self.post, content='用户评论', creator_id='user:admin', creator_name='用户')
        ArticlePostComment.objects.filter(pk=row.pk).update(created_at=self.at)
        result = self.fetch(self.a.pk)
        self.assertEqual(result['overview']['received'], 1)
        self.assertEqual(result['overview']['interactions'], 0)

    def test_money_boundaries_and_double_sided_flow(self):
        for key, actor, kind, amount, at in [('opening', self.a, 'opening', '10000', self.at),
            ('in', self.a, 'market', '0.10', self.at), ('out', self.b, 'market', '-0.10', self.at),
            ('last', self.a, 'post', '0.20', self.at.replace(day=2, hour=23, minute=59)),
            ('excluded', self.a, 'post', '9.99', self.at.replace(day=3, hour=0))]:
            WorldLedger.objects.create(pk=key, agent_id=actor.pk, kind=kind, amount=Decimal(amount), created_at=at)
        result = self.fetch()
        self.assertEqual(result['overview']['income'], '0.30')
        self.assertEqual(result['overview']['expense'], '0.10')
        self.assertEqual(result['overview']['net'], '0.20')
        self.assertEqual(sum(Decimal(row['income']) for row in result['daily']), Decimal('0.30'))
        self.assertEqual(sum(Decimal(row['income']) for row in result['comparison']), Decimal('0.30'))
        self.assertEqual(self.fetch(self.b.pk)['overview']['expense'], '0.10')

    def test_resident_filter_limits_business_sources_but_keeps_inbound_social(self):
        from rest_framework.test import APIRequestFactory
        from .queries import load_facts

        for agent in (self.a, self.b):
            farm = AgentFarm.objects.create(pk=agent.pk, owner_id='admin', actor_name=agent.name)
            FarmOperation.objects.create(pk='farm-'+agent.pk, farm=farm, opportunity_id='opp-'+agent.pk,
                operation={'kind': 'harvest'}, result={}, created_at=self.at)
            WorldLedger.objects.create(pk='ledger-'+agent.pk, agent_id=agent.pk, kind='farm',
                                       amount=Decimal('1'), created_at=self.at)
        moment = Moment.objects.create(pk='selected-moment', owner_id='admin', actor_id='agent-id:'+self.a.pk,
                                       identity={'name': self.a.name}, content='动态', created_at=self.at)
        MomentComment.objects.create(pk='inbound-comment', moment=moment, actor_id='agent-id:'+self.b.pk,
                                     identity={'name': self.b.name}, content='回复', created_at=self.at)
        request = APIRequestFactory().get('/')
        request.user = self.user
        facts = load_facts(request, 'admin', self.at-timedelta(minutes=1), self.at+timedelta(minutes=1),
                           actor=self.a.pk)
        self.assertEqual({event.actor for event in facts.events if event.category == 'farm'}, {self.a.pk})
        self.assertEqual({entry.agent_id for entry in facts.ledger}, {self.a.pk})
        self.assertTrue(any(event.actor == self.b.pk and event.peer == self.a.pk and event.category == 'social'
                            for event in facts.events))
        self.assertEqual(self.fetch(self.a.pk)['overview']['received'], 1)

    def test_world_and_selected_resident_count_their_own_ended_fights(self):
        for agent in (self.a, self.b):
            run = Exploration.objects.create(pk='run-'+agent.pk, actor_id=agent.pk, actor_name=agent.name,
                owner_id='admin', catalog_id='test', status='completed', created_at=self.at, ended_at=self.at)
            CombatFact.objects.create(pk='depart-'+agent.pk, actor_id=agent.pk, owner_id='admin',
                exploration_id=run.pk, sequence=1, kind='depart', digest='test', created_at=self.at)
            CombatEncounter.objects.create(pk='encounter-'+agent.pk, owner_id='admin', actor_id=agent.pk,
                exploration_id=run.pk, number=1, monster={'id': 'slime'}, result={'killed': True},
                ended_at=self.at)
        self.assertEqual(self.fetch()['outcomes']['explorations'], 2)
        self.assertEqual(self.fetch()['outcomes']['wins'], 2)
        self.assertEqual(self.fetch(self.a.pk)['outcomes']['explorations'], 1)
        self.assertEqual(self.fetch(self.a.pk)['outcomes']['wins'], 1)
        self.assertEqual(self.fetch(self.b.pk)['outcomes']['wins'], 1)

    def investment(self, key, side, amount, profit='0', trade_actor=None):
        ledger_actor, trade_actor = self.a, trade_actor or self.a
        decision = InvestmentDecision.objects.create(pk='decision:'+key, owner_id='admin', actor_id=trade_actor.pk,
            actor_name=trade_actor.name, reference_date=self.at.date(), execution_date=self.at.date())
        InvestmentTrade.objects.create(pk=key, owner_id='admin', actor_id=trade_actor.pk, actor_name=trade_actor.name,
            decision=decision, operation={'side': side, 'code': '000001', 'quantity': 100},
            result={'realized_profit': profit, 'cash_delta': amount}, created_at=self.at)
        WorldLedger.objects.create(pk='investment:'+key, agent_id=ledger_actor.pk, agent_name=ledger_actor.name,
            kind='investment', amount=Decimal(amount), created_at=self.at,
            snapshot={'trade_id': key, 'code': '000001', 'side': side})

    def test_investment_flow_counts_realized_profit_only(self):
        self.investment('buy', 'buy', '-1000.00')
        self.investment('win', 'sell', '600.00', '200.00')
        self.investment('loss', 'sell', '300.00', '-200.00')
        result = self.fetch()
        self.assertEqual(result['overview']['income'], '200.00')
        self.assertEqual(result['overview']['expense'], '200.00')
        self.assertEqual(result['overview']['net'], '0.00')

    def test_investment_bad_profit_and_foreign_trade_are_ignored(self):
        self.investment('broken', 'sell', '600.00', 'not-a-number')
        self.investment('foreign', 'sell', '600.00', '200.00', trade_actor=self.b)
        result = self.fetch()
        self.assertEqual(result['overview']['income'], '0.00')
        self.assertEqual(result['overview']['expense'], '0.00')

    def test_investment_ledger_hides_buy_and_shows_profit(self):
        self.investment('buy', 'buy', '-1000.00')
        self.investment('sell', 'sell', '600.00', '200.00')
        response = self.client.get('/api/settings/agent-world/analytics/ledger/', {
            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk,
        })
        self.assertEqual(response.status_code, 200, response.data)
        items = response.data['data']['items']
        self.assertEqual([row['id'] for row in items], ['investment:sell'])
        self.assertEqual(items[0]['amount'], '200.00')

    def test_business_success_and_cross_day_outcomes(self):
        farm = AgentFarm.objects.create(pk=self.a.pk, owner_id='admin', actor_name=self.a.name)
        for key, kind, result in [('harvest', 'harvest', {}), ('collect', 'collect', {}), ('failed', 'harvest', {'success': False})]:
            FarmOperation.objects.create(pk=key, farm=farm, opportunity_id=key, operation={'kind': kind}, result=result, created_at=self.at)
        TravelJourney.objects.create(pk='journey', actor_id=self.a.pk, owner_id='admin', status='completed',
            departed_at=self.at-timedelta(days=1), returned_at=self.at, destination_id='city')
        run = Exploration.objects.create(pk='adventure', actor_id=self.a.pk, actor_name=self.a.name, owner_id='admin',
            catalog_id='test', status='completed', created_at=self.at-timedelta(days=1), ended_at=self.at)
        CombatFact.objects.create(pk='depart', actor_id=self.a.pk, owner_id='admin', exploration_id=run.pk,
            sequence=1, kind='depart', digest='test', created_at=self.at-timedelta(days=1))
        CombatEncounter.objects.create(pk='battle', actor_id=self.a.pk, owner_id='admin', exploration_id=run.pk,
            number=1, started_at=self.at-timedelta(days=1), ended_at=self.at, result={'killed': True})
        result = self.fetch()
        self.assertEqual(result['outcomes'], {'harvests': 1, 'collections': 1, 'journeys': 1, 'destinations': 1, 'explorations': 1, 'wins': 1})
        counts = {row['key']: row['count'] for row in result['categories']}
        self.assertEqual(counts['farm'], 2)
        self.assertEqual(counts['travel'], 0)
        self.assertEqual(counts['exploration'], 0)

    def test_farm_operations_do_not_fetch_repeated_full_farm_state(self):
        farm = AgentFarm.objects.create(pk=self.a.pk, owner_id='admin', actor_name=self.a.name,
                                        state={'large': 'x' * 10000})
        FarmOperation.objects.create(pk='harvest-projection', farm=farm, opportunity_id='harvest-projection',
                                     operation={'kind': 'harvest'}, result={}, created_at=self.at)
        with CaptureQueriesContext(connection) as captured:
            result = self.fetch()
        self.assertEqual(result['outcomes']['harvests'], 1)
        queries = [query['sql'] for query in captured.captured_queries
                   if 'system_settings_farmoperation' in query['sql'].lower()
                   and 'join' in query['sql'].lower()]
        self.assertTrue(queries)
        self.assertFalse(any('"system_settings_agentfarm"."state"' in query.lower() for query in queries))

    def test_combat_comparison_does_not_fetch_unused_run_state(self):
        run = Exploration.objects.create(pk='projection-run', actor_id=self.a.pk, actor_name=self.a.name,
            owner_id='admin', catalog_id='test', status='completed', state={'large': 'x' * 10000},
            created_at=self.at, ended_at=self.at)
        CombatFact.objects.create(pk='projection-depart', actor_id=self.a.pk, owner_id='admin',
            exploration_id=run.pk, sequence=1, kind='depart', digest='test', created_at=self.at)
        with CaptureQueriesContext(connection) as captured:
            result = self.fetch(self.a.pk)
        self.assertEqual(result['combatComparison'][0]['explorations'], 1)
        queries = [query['sql'].lower() for query in captured.captured_queries
                   if '"system_settings_exploration"."snapshot"' in query['sql'].lower()
                   and '"system_settings_exploration"."result"' in query['sql'].lower()]
        self.assertTrue(queries)
        self.assertFalse(any('"system_settings_exploration"."state"' in query for query in queries))

    def test_article_interactions_do_not_fetch_repeated_article_content(self):
        Article.objects.filter(pk=self.post.pk).update(content='正文' * 10000)
        for number in range(3):
            row = ArticlePostComment.objects.create(article=self.post, content='回复',
                creator_id='agent-id:'+self.b.pk, actor_agent_id=self.b.pk)
            ArticlePostComment.objects.filter(pk=row.pk).update(created_at=self.at)
        with CaptureQueriesContext(connection) as captured:
            result = self.fetch(self.a.pk)
        self.assertEqual(result['overview']['received'], 3)
        queries = [query['sql'].lower() for query in captured.captured_queries
                   if 'article_post_comments' in query['sql'].lower() and ' join ' in query['sql'].lower()]
        self.assertTrue(queries)
        self.assertFalse(any('"articles"."content"' in query for query in queries))
        self.assertFalse(any('"article_post_comments"."content"' in query for query in queries))

    def test_single_resident_only_loads_their_kill_receipts(self):
        from .combat_kills import load_combat_kills
        with patch('system_settings.agent_world.analytics.queries.load_combat_kills', wraps=load_combat_kills) as load:
            self.fetch(self.a.pk)
        self.assertEqual(load.call_args.kwargs['actor_ids'], {self.a.pk})

    def test_deleted_resident_and_same_name_are_distinct(self):
        original_id = self.a.pk
        name = self.a.name
        self.a.delete()
        replacement = Agent.objects.create(name=name)
        LifeProfile.objects.create(pk=replacement.pk, owner_id='admin')
        result = self.fetch(original_id)
        identities = {row['id']: row for row in result['residents']}
        self.assertTrue(identities[original_id]['departed'])
        self.assertFalse(identities[replacement.pk]['departed'])
        self.assertEqual(result['overview']['publications'], 1)
        self.assertEqual(self.fetch(replacement.pk)['overview']['publications'], 0)

    def test_other_account_and_hidden_collection(self):
        private = Anthology.objects.create(title='私有', type='agent', user_id='elsewhere', permission='private')
        Article.objects.create(title='隐藏', content='test', coll_id=private.pk, agent_post_author_id=self.a.pk, created_at=self.at)
        stranger = Agent.objects.create(name='别人居民')
        LifeProfile.objects.create(pk=stranger.pk, owner_id='elsewhere')
        # Use a regular account to exercise document visibility as well as actor ownership.
        user = User.objects.create_user('reader', password='test')
        self.client.force_authenticate(user)
        response = self.client.get('/api/settings/agent-world/analytics/', {'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.fetch()['overview']['publications'], 0)

    def test_custom_work_not_builtin_double_count(self):
        custom = AgentTask.objects.create(name='自定义', task_kind='custom', agent=self.b)
        builtin = AgentTask.objects.create(name='旅行', task_kind='travel', agent=self.b)
        AgentRunRecord.objects.create(task=custom, task_name='自定义', agent=self.b, started_at=self.at, status='success')
        AgentRunRecord.objects.create(task=builtin, task_name='旅行', agent=self.b, started_at=self.at, status='success')
        result = self.fetch(self.b.pk)
        self.assertEqual(next(row['count'] for row in result['categories'] if row['key']=='work'), 1)

    def test_social_read_logs_do_not_count_and_comments_do(self):
        moment = Moment.objects.create(pk='moment', owner_id='admin', actor_id='agent-id:'+self.a.pk,
            identity={'name': self.a.name}, content='分享', created_at=self.at)
        MomentComment.objects.create(pk='reply', moment=moment, actor_id='agent-id:'+self.b.pk,
            identity={'name': self.b.name}, content='留言', created_at=self.at)
        AgentActivity.objects.create(event_key='social-log', agent=self.b, title='浏览', activity_type='interaction',
            action='social_read', occurred_at=self.at, metadata={'owner_id': 'admin', 'result': {}})
        result = self.fetch()
        self.assertEqual(result['overview']['publications'], 2)
        self.assertEqual(result['overview']['interactions'], 1)
        self.assertEqual(result['overview']['received'], 1)
        self.assertEqual(result['overview']['activeResidents'], 2)
        self.assertEqual(result['overview']['activeDays'], 2)


    def test_unassigned_resident_is_selectable_without_other_accounts_assets(self):
        free = Agent.objects.create(name='尚未安排生活')
        result = self.fetch(free.pk)
        self.assertEqual(result['overview']['activeResidents'], 0)
        self.assertTrue(any(row['id'] == free.pk for row in result['residents']))

    def test_multi_resident_work_starts_and_failures(self):
        task = AgentTask.objects.create(name='协作', task_kind='custom', agent=self.a)
        AgentRunRecord.objects.create(task=task, task_name='协作', agent=self.a, started_at=self.at, status='success',
            agent_runs=[{'agent': self.a.pk}, {'agent': self.b.pk}])
        AgentRunRecord.objects.create(task=task, task_name='失败', agent=self.a, started_at=self.at, status='failed')
        AgentRunRecord.objects.create(task=task, task_name='进行中', agent=self.a, started_at=self.at, status='running')
        result = self.fetch()
        self.assertEqual(next(row['count'] for row in result['categories'] if row['key'] == 'work'), 2)

    def test_unfinished_activities_are_excluded_until_completed(self):
        from ..market_models import MarketSession, MarketTransaction
        from ..fishing.models import FishingEvent, FishingTrip

        session = MarketSession.objects.create(
            pk='open-market', owner_id='admin', actor_id=self.a.pk, actor_name=self.a.name,
            status='active', created_at=self.at, expires_at=self.at + timedelta(minutes=5),
        )
        MarketTransaction.objects.create(
            pk='tx-open', owner_id='admin', session=session, actor_id=self.a.pk, actor_name=self.a.name,
            operation={'kind': 'sell'}, result={'success': True, 'name': '番茄'}, created_at=self.at,
        )
        WorldLedger.objects.create(
            pk='market:tx-open:' + self.a.pk, agent_id=self.a.pk, agent_name=self.a.name,
            kind='market', amount=Decimal('12.50'), created_at=self.at,
            snapshot={'market_transaction_id': 'tx-open'},
        )
        journey = TravelJourney.objects.create(
            pk='open-travel', actor_id=self.a.pk, owner_id='admin', status='active',
            destination_id='dest-1', departed_at=self.at,
        )
        trip = FishingTrip.objects.create(
            id='open-fish', life_item_id='open-fish', owner_id='admin',
            actor_id=self.a.pk, actor_name=self.a.name, status='active', departed_at=self.at,
        )
        FishingEvent.objects.create(
            id='open-fish:1', trip=trip, sequence=1, kind='cast',
            data={'outcome': {'kind': 'fish'}, 'catch': {'king': False}, 'experience': 10},
            created_at=self.at,
        )

        during = self.fetch(self.a.pk)
        cats = {row['key']: row['count'] for row in during['categories']}
        self.assertEqual(cats['market'], 0)
        self.assertEqual(cats['travel'], 0)
        self.assertEqual(cats['fishing'], 0)
        self.assertEqual(during['overview']['income'], '0.00')
        self.assertEqual(during['fishingComparison'][0]['trips'], 0)
        self.assertEqual(during['fishingComparison'][0]['casts'], 0)
        ledger_during = self.client.get('/api/settings/agent-world/analytics/ledger/', {
            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk,
        }).data['data']['items']
        self.assertEqual(ledger_during, [])

        MarketSession.objects.filter(pk=session.pk).update(status='closed', ended_at=self.at + timedelta(minutes=2))
        TravelJourney.objects.filter(pk=journey.pk).update(status='completed', returned_at=self.at + timedelta(hours=1))
        FishingTrip.objects.filter(pk=trip.pk).update(status='completed', ended_at=self.at + timedelta(minutes=30))

        after = self.fetch(self.a.pk)
        cats = {row['key']: row['count'] for row in after['categories']}
        self.assertEqual(cats['market'], 1)
        self.assertEqual(cats['travel'], 1)
        self.assertEqual(cats['fishing'], 1)
        self.assertEqual(after['overview']['income'], '12.50')
        self.assertEqual(after['fishingComparison'][0]['trips'], 1)
        self.assertEqual(after['fishingComparison'][0]['casts'], 1)
        ledger_after = self.client.get('/api/settings/agent-world/analytics/ledger/', {
            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk,
        }).data['data']['items']
        self.assertEqual(len(ledger_after), 1)

    def test_actor_permission_and_window_bounded_query_count(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        foreign = Agent.objects.create(name='其他账号')
        LifeProfile.objects.create(pk=foreign.pk, owner_id='elsewhere')
        response = self.client.get('/api/settings/agent-world/analytics/', {
            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': foreign.pk})
        self.assertEqual(response.status_code, 403)
        with CaptureQueriesContext(connection) as short:
            self.fetch()
        with CaptureQueriesContext(connection) as long:
            self.fetch(start_date='2026-01-01', end_date='2026-10-02')
        self.assertEqual(len(short), len(long))
        added = [Agent(id=f'extra-{index}', name=f'额外居民{index}') for index in range(12)]
        Agent.objects.bulk_create(added)
        LifeProfile.objects.bulk_create([LifeProfile(id=agent.pk, owner_id='admin') for agent in added])
        with CaptureQueriesContext(connection) as populated:
            self.fetch()
        self.assertEqual(len(short), len(populated))

    def test_legacy_counterpart_does_not_assign_received_to_same_name(self):
        self.activity(activity_type='interaction', action='comment', counterpart_type='agent',
            counterpart_id='agent:'+self.b.name, counterpart_name=self.b.name)
        self.assertEqual(self.fetch(self.b.pk)['overview']['received'], 0)

    def test_daily_and_resident_totals_remain_consistent_after_repeat_restore(self):
        self.activity(activity_type='interaction', action='comment', counterpart_id='agent-id:'+self.b.pk)
        first = self.fetch()
        AgentActivity.objects.update_or_create(event_key='event', defaults={'status': 'success'})
        second = self.fetch()
        self.assertEqual(first, second)
        self.assertEqual(sum(row['activeDays'] for row in second['comparison']), second['overview']['activeDays'])
        self.assertEqual(sum(row['publications'] for row in second['comparison']), second['overview']['publications'])
        self.assertEqual(sum(row['interactions'] for row in second['comparison']), second['overview']['interactions'])


    def test_annotations_initial_comment_and_reply_are_not_duplicated(self):
        annotation = ArticleAnnotation.objects.create(article=self.post, selected_text='测试', start_offset=0,
            end_offset=2, creator_type='agent', creator_id='agent-id:'+self.b.pk, creator_name=self.b.name)
        first = ArticleAnnotationComment.objects.create(annotation=annotation, content='第一条',
            creator_type='agent', creator_id='agent-id:'+self.b.pk, creator_name=self.b.name)
        reply = ArticleAnnotationComment.objects.create(annotation=annotation, content='用户回复', creator_id='user:admin')
        ArticleAnnotation.objects.filter(pk=annotation.pk).update(created_at=self.at)
        ArticleAnnotationComment.objects.filter(pk=first.pk).update(created_at=self.at)
        ArticleAnnotationComment.objects.filter(pk=reply.pk).update(created_at=self.at+timedelta(minutes=1))
        self.assertEqual(self.fetch(self.b.pk)['overview']['interactions'], 1)
        self.assertEqual(self.fetch(self.a.pk)['overview']['received'], 2)

    def test_authentication_and_invalid_dates(self):
        self.assertEqual(self.client.get('/api/settings/agent-world/analytics/', {'start_date': 'bad', 'end_date': '2026-10-02'}).status_code, 400)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get('/api/settings/agent-world/analytics/').status_code, (401, 403))


class AnalyticsSnapshotTests(TransactionTestCase):
    setUp = AnalyticsTests.setUp

    def test_postgresql_snapshot_reuses_departures_and_returns_timing(self):
        if connection.vendor != 'postgresql':
            self.skipTest('一致性快照使用 PostgreSQL')
        from .queries import load_facts

        run = Exploration.objects.create(pk='snapshot-run', owner_id='admin', actor_id=self.a.pk,
            actor_name=self.a.name, catalog_id='test', status='completed', ended_at=self.at)
        CombatFact.objects.create(pk='snapshot-depart', owner_id='admin', actor_id=self.a.pk,
            exploration_id=run.pk, kind='depart', sequence=1, digest='test', created_at=self.at)
        with patch('system_settings.agent_world.analytics.views.load_facts', wraps=load_facts) as loaded:
            response = self.client.get('/api/settings/agent-world/analytics/', {
                'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(loaded.call_args.kwargs['include_daily'])
        self.assertEqual(response.data['data']['combatComparison'][0]['explorations'], 1)
        self.assertIn('total;dur=', response.headers['Server-Timing'])


class CombatAnalyticsTests(AnalyticsTests):
    def exploration(self, key, actor, status='completed', owner='admin', departed=True, at=None, **values):
        run = Exploration.objects.create(pk=key, owner_id=owner, actor_id=actor.pk, actor_name=actor.name,
            catalog_id='test', status=status, elapsed_seconds=values.get('elapsed', 600),
            snapshot={'plan': {'dungeon_id': 'dungeon.moss_cave'}},
            result={'kills': values.get('kills', 5), 'experience': 100, 'energy': 4, 'potions_used': {'heal': 2}},
            ended_at=None if status in ('active', 'paused') else self.at)
        if departed:
            CombatFact.objects.create(pk=key+':depart', owner_id=owner, actor_id=actor.pk, exploration_id=key,
                kind='depart', sequence=CombatFact.objects.filter(actor_id=actor.pk).count()+1,
                digest='test', created_at=at or self.at)
        return run

    def test_departures_are_reused_without_admitting_blank_actor_facts(self):
        run = self.exploration('blank-departure', self.a, departed=False)
        CombatFact.objects.create(pk='blank-departure-1', owner_id='admin', actor_id='', exploration_id=run.pk,
            kind='depart', sequence=1, digest='test', created_at=self.at)
        row = next(row for row in self.fetch()['combatComparison'] if row['id'] == self.a.pk)
        self.assertEqual(row['explorations'], 0)

        CombatFact.objects.create(pk='valid-departure', owner_id='admin', actor_id=self.a.pk,
            exploration_id=run.pk, kind='depart', sequence=1, digest='test', created_at=self.at)
        CombatFact.objects.create(pk='blank-departure-2', owner_id='admin', actor_id='', exploration_id=run.pk,
            kind='depart', sequence=2, digest='test', created_at=self.at)
        with CaptureQueriesContext(connection) as captured:
            result = self.fetch()
        captured_queries = list(captured.captured_queries)
        row = next(row for row in result['combatComparison'] if row['id'] == self.a.pk)
        self.assertEqual(row['explorations'], 1)
        self.assertEqual(self.fetch(self.a.pk)['combatComparison'][0]['explorations'], 1)
        departure_queries = [query['sql'] for query in captured_queries
            if 'FROM "system_settings_combatfact"' in query['sql']
            and '"system_settings_combatfact"."kind" = \'depart\'' in query['sql']]
        self.assertEqual(len(departure_queries), 1, departure_queries)

    def test_departure_cohort_outcomes_dedup_and_actor_filter(self):
        run = self.exploration('complete', self.a)
        self.exploration('fallen', self.a, status='fallen', elapsed=300)
        self.exploration('active', self.a, status='active', elapsed=150)
        self.exploration('prepared-failed', self.a, status='failed', departed=False, kills=0)
        self.exploration('old-departure', self.a, at=self.at-timedelta(days=3))
        self.exploration('other-resident', self.b)
        CombatFact.objects.create(pk='duplicate-depart', owner_id='admin', actor_id=self.a.pk, exploration_id=run.pk,
            kind='depart', sequence=50, digest='test', created_at=self.at)
        CombatEncounter.objects.create(pk='boss-win', owner_id='admin', actor_id=self.a.pk, exploration_id=run.pk,
            number=1, monster={'id':'boss', 'name':'首领', 'rank':'boss', 'level':10}, result={'killed':True}, ended_at=self.at)
        result = self.fetch()
        row = next(row for row in result['combatComparison'] if row['id']==self.a.pk)
        self.assertEqual((row['explorations'],row['settled'],row['ongoing']), (2,2,1))
        self.assertEqual((row['successRate'],row['elapsedSeconds'],row['kills'],row['bossKills']), (50.0,900,10,1))
        self.assertEqual((row['energy'],row['potions'],row['experience']), (8,4,200))
        self.assertEqual(row['monsters'][0]['highestLevel'],10)
        self.assertEqual(row['unclassifiedKills'],9)
        self.assertEqual(result['combatComparison'],self.fetch()['combatComparison'])
        self.assertEqual([row['id'] for row in self.fetch(self.b.pk)['combatComparison']],[self.b.pk])

    def test_missing_departure_is_reported_instead_of_inventing_a_date(self):
        # 归档删除出发事实后，创建时间不能证明实际出发日期。
        archived = self.exploration('archived-run', self.a, departed=False)
        Exploration.objects.filter(pk=archived.pk).update(created_at=self.at)
        never_started = self.exploration('never-started', self.a, status='failed', departed=False, kills=0)
        Exploration.objects.filter(pk=never_started.pk).update(created_at=self.at)
        result = self.fetch()
        row = next(row for row in result['combatComparison'] if row['id']==self.a.pk)
        self.assertEqual((row['explorations'],row['settled'],row['completed']), (0,0,0))
        self.assertTrue(any('缺少真实出发时间' in note for note in result['notes']))

    def test_missing_departure_is_reported_for_a_run_created_before_the_window(self):
        run = self.exploration('missing-cross-window', self.a, departed=False)
        Exploration.objects.filter(pk=run.pk).update(created_at=self.at-timedelta(days=3), ended_at=self.at)
        result = self.fetch(self.a.pk)
        self.assertTrue(any('缺少真实出发时间' in note for note in result['notes']))
        self.assertEqual(result['combatComparison'][0]['explorations'], 0)

    def test_departure_is_not_attributed_to_the_earlier_creation_date(self):
        run = self.exploration('delayed-departure', self.a, at=self.at+timedelta(days=1))
        Exploration.objects.filter(pk=run.pk).update(created_at=self.at)
        first = self.fetch(start_date='2026-10-01', end_date='2026-10-01')
        second = self.fetch(start_date='2026-10-02', end_date='2026-10-02')
        first_row = next(row for row in first['combatComparison'] if row['id'] == self.a.pk)
        second_row = next(row for row in second['combatComparison'] if row['id'] == self.a.pk)
        self.assertEqual((first_row['explorations'], second_row['explorations']), (0, 1))
        self.assertEqual(next(row['count'] for row in first['categories'] if row['key'] == 'exploration'), 0)
        self.assertEqual(next(row['count'] for row in second['categories'] if row['key'] == 'exploration'), 1)

    def test_empty_ongoing_and_foreign_owner_records(self):
        self.exploration('foreign', self.a, owner='other', kills=99)
        self.exploration('only-active', self.b, status='paused', kills=0, elapsed=0)
        rows = {row['id']:row for row in self.fetch()['combatComparison']}
        self.assertEqual(rows[self.a.pk]['explorations'],0)
        self.assertIsNone(rows[self.a.pk]['successRate'])
        self.assertEqual(rows[self.b.pk]['ongoing'],1)
        self.assertEqual((rows[self.b.pk]['explorations'], rows[self.b.pk]['kills']), (0, 0))
        self.assertIsNone(rows[self.b.pk]['successRate'])
        self.assertIsNone(rows[self.b.pk]['killsPerHour'])

    def test_job_level_uses_progression_then_snapshot_and_stays_empty_without_data(self):
        run = self.exploration('snapshot-later', self.b)
        row = next(row for row in self.fetch()['combatComparison'] if row['id']==self.b.pk)
        self.assertEqual((row['jobName'],row['jobLevel']),(None,None))
        CombatProfile.objects.create(pk=self.a.pk, owner_id='admin', actor_name=self.a.name,
            catalog_id='test', progression={'job':'job.priest','level':7})
        self.exploration('with-profile', self.a)
        run.snapshot = {**run.snapshot, 'progression': {'job':'job.mage','level':12}}
        run.save(update_fields=['snapshot'])
        rows = {row['id']:row for row in self.fetch()['combatComparison']}
        self.assertEqual((rows[self.a.pk]['jobName'],rows[self.a.pk]['jobLevel']),('牧师',7))
        self.assertEqual((rows[self.b.pk]['jobName'],rows[self.b.pk]['jobLevel']),('法师',12))

    def test_job_names_use_versioned_catalog_and_bard_fallback(self):
        CombatCatalog.objects.create(pk='test', digest='test', tables={'professions': [
            {'id': 'job.bard', 'name': '目录中的吟游诗人'},
            {'id': 'job.future', 'name': '新职业'},
        ]})
        profile = CombatProfile.objects.create(pk=self.a.pk, owner_id='admin', actor_name=self.a.name,
            catalog_id='test', progression={'job': 'job.bard', 'level': 15})
        run = self.exploration('snapshot-job', self.b)
        run.snapshot['progression'] = {'job': 'job.future', 'level': 12}
        run.save(update_fields=['snapshot'])
        rows = {row['id']: row for row in self.fetch()['combatComparison']}
        self.assertEqual(rows[self.a.pk]['jobName'], '目录中的吟游诗人')
        self.assertEqual(rows[self.b.pk]['jobName'], '新职业')
        profile.catalog_id = 'missing'
        for job_id, name in [('bard', '吟游诗人'), ('musician', '乐师'), ('cursesinger', '咒歌者'),
                             ('battleconductor', '战歌指挥'), ('requiemsinger', '镇魂歌者'),
                             ('virtuoso', '琴圣'), ('sonomancer', '魔音术士'), ('unknown', 'job.unknown')]:
            with self.subTest(job=job_id):
                profile.progression['job'] = 'job.' + job_id
                profile.save(update_fields=['catalog_id', 'progression'])
                row = next(row for row in self.fetch()['combatComparison'] if row['id'] == self.a.pk)
                self.assertEqual(row['jobName'], name)

    def party_kill(self, run, unit, *, template='monster.slime', rank='normal', shared=None, at=None, owner='admin'):
        from ..combat.party_models import AdventureEvent, AdventureMember, AdventureParty
        run.snapshot['party_id']='party-test';run.save(update_fields=['snapshot'])
        party, _ = AdventureParty.objects.get_or_create(pk='party-test', defaults={'owner_id':run.owner_id,
            'catalog_id':'test', 'dungeon_id':'test', 'leader_id':run.actor_id,
            'status':'completed', 'ends_at':self.at})
        if party.owner_id == run.owner_id:
            AdventureMember.objects.get_or_create(pk='member:'+run.pk, defaults={'party_id':party.pk,
                'exploration_id':run.pk, 'owner_id':run.owner_id, 'actor_id':run.actor_id,
                'active':False, 'joined_at':self.at, 'ends_at':self.at, 'left_at':self.at})
        shared=shared or 'shared-'+unit
        AdventureEvent.objects.get_or_create(pk=shared,defaults={'party_id':'party-test','owner_id':owner,
            'sequence':AdventureEvent.objects.count()+1,'kind':'round','digest':'test','created_at':at or self.at})
        return CombatFact.objects.create(pk=f'{run.pk}:{unit}:{CombatFact.objects.count()}',owner_id=owner,
            actor_id=run.actor_id,exploration_id=run.pk,sequence=CombatFact.objects.filter(actor_id=run.actor_id).count()+1,
            kind='round',digest='test',created_at=self.at,payload={'shared_event_id':shared,'events':[
                {'kind':'kill','monster':{'id':template,'unit_id':unit,'name':template,'rank':rank,'level':20},'experience':10,'rewards':[]}]})

    def test_unfinished_battle_has_status_only_and_no_round_statistics(self):
        from ..combat.party_models import AdventureParty

        run = self.exploration('ongoing-battle', self.a, status='active', kills=1, elapsed=300)
        self.party_kill(run, 'ongoing-unit')
        AdventureParty.objects.filter(pk='party-test').update(status='active')
        with CaptureQueriesContext(connection) as captured:
            result = self.fetch()
        row = next(item for item in result['combatComparison'] if item['id'] == self.a.pk)
        self.assertEqual((row['ongoing'], row['explorations'], row['kills'], row['experience'], row['elapsedSeconds']),
                         (1, 0, 0, 0, 0))
        self.assertEqual(result['outcomes']['wins'], 0)
        self.assertEqual(next(item['count'] for item in result['categories'] if item['key'] == 'exploration'), 0)
        self.assertFalse(any('system_settings_combatfact' in item['sql'].lower()
            and '"kind" = \'round\'' in item['sql'].lower() for item in captured.captured_queries))

        # A member who has left still waits for the whole party to finish.
        Exploration.objects.filter(pk=run.pk).update(status='recalled', ended_at=self.at)
        still_open = self.fetch()
        self.assertEqual(still_open['outcomes']['wins'], 0)
        self.assertEqual(next(item for item in still_open['combatComparison'] if item['id'] == self.a.pk)['kills'], 0)
        AdventureParty.objects.filter(pk='party-test').update(status='completed')
        finished = self.fetch()
        row = next(item for item in finished['combatComparison'] if item['id'] == self.a.pk)
        self.assertEqual((row['ongoing'], row['explorations'], row['kills'], row['elapsedSeconds']), (0, 1, 1, 300))
        self.assertEqual(finished['outcomes']['wins'], 1)

    def test_completed_party_flag_is_insufficient_while_a_member_is_still_running(self):
        first = self.exploration('member-finished', self.a, kills=1)
        second = self.exploration('member-running', self.b, status='active', kills=1)
        self.party_kill(first, 'shared-unit')
        self.party_kill(second, 'shared-unit')
        pending = self.fetch()
        rows = {item['id']: item for item in pending['combatComparison']}
        self.assertEqual((rows[self.a.pk]['kills'], rows[self.b.pk]['kills'], pending['outcomes']['wins']), (0, 0, 0))
        self.assertEqual(rows[self.b.pk]['ongoing'], 1)
        Exploration.objects.filter(pk=second.pk).update(status='completed', ended_at=self.at)
        finished = self.fetch()
        rows = {item['id']: item for item in finished['combatComparison']}
        self.assertEqual((rows[self.a.pk]['kills'], rows[self.b.pk]['kills'], finished['outcomes']['wins']), (1, 1, 1))

    def test_party_members_each_count_success_experience_and_all_monsters_without_wave_double_count(self):
        a=self.exploration('party-a',self.a,kills=3)
        b=self.exploration('party-b',self.b,kills=3)
        a.result.update(experience=83,elixirs_used={'healing:1':2,'fury:2':1});a.save(update_fields=['result'])
        b.result.update(experience=127,elixirs_used={'healing:1':1});b.save(update_fields=['result'])
        for run in (a,b):
            self.party_kill(run,'normal-1')
            self.party_kill(run,'normal-2')
            self.party_kill(run,'boss-1',template='monster.moss_king',rank='boss')
            # A duplicated personal receipt and a wave-level encounter must not add kills.
            self.party_kill(run,'normal-1')
            CombatEncounter.objects.create(pk=run.pk+':wave',owner_id='admin',actor_id=run.actor_id,exploration_id=run.pk,
                number=1,monster={'id':'monster.slime','rank':'normal','level':20},result={'killed':True},ended_at=self.at)
        result=self.fetch();rows={row['id']:row for row in result['combatComparison']}
        for row in rows.values():
            self.assertEqual((row['explorations'],row['completed'],row['successRate']),(1,1,100.0))
            self.assertEqual((row['kills'],row['bossKills'],row['unclassifiedKills']),(3,1,0))
            self.assertEqual({m['id']:m['kills'] for m in row['monsters']},{'monster.slime':2,'monster.moss_king':1})
        self.assertEqual((rows[self.a.pk]['experience'],rows[self.a.pk]['potions']),(83,5))
        self.assertEqual((rows[self.b.pk]['experience'],rows[self.b.pk]['potions']),(127,3))
        self.assertEqual(result['outcomes']['wins'],3)
        self.assertEqual(self.fetch(self.a.pk)['outcomes']['wins'],3)
        self.assertEqual(len(self.fetch(self.b.pk)['combatComparison']),1)
        self.assertEqual(self.fetch()['combatComparison'],result['combatComparison'])

    def test_party_partial_clear_counts_before_wave_end_and_never_infers_unearned_kills(self):
        run=self.exploration('partial-party',self.a,status='recalled',kills=1)
        self.party_kill(run,'killed-unit',template='monster.moss_king',rank='boss')
        # The wave encounter remains unfinished; its other monsters were not killed by this member.
        CombatEncounter.objects.create(pk='unfinished-wave',owner_id='admin',actor_id=self.a.pk,exploration_id=run.pk,
            number=1,monster={'id':'other','monsters':[{'id':'other'}]},result={},ended_at=self.at)
        row=next(row for row in self.fetch()['combatComparison'] if row['id']==self.a.pk)
        self.assertEqual((row['kills'],row['bossKills'],row['unclassifiedKills']),(1,1,0))
        self.assertEqual(row['monsters'][0]['id'],'monster.moss_king')
        self.assertEqual((row['recalled'],row['successRate']),(1,0.0))

    def test_party_outcome_window_uses_shared_kill_time_and_cohort_keeps_later_results(self):
        run=self.exploration('cross-date-party',self.a,kills=1)
        # The personal receipt is in the selected interval; the shared event occurred later.
        self.party_kill(run,'later-kill',at=self.at+timedelta(days=3))
        result=self.fetch();row=next(row for row in result['combatComparison'] if row['id']==self.a.pk)
        self.assertEqual((row['kills'],row['unclassifiedKills']),(1,0))
        self.assertEqual(result['outcomes']['wins'],0)
        later=self.fetch(start_date='2026-10-04',end_date='2026-10-04')
        self.assertEqual(later['outcomes']['wins'],1)
        self.assertTrue(all(row['explorations']==0 for row in later['combatComparison']))

    def test_party_foreign_receipts_and_missing_unit_ids_cannot_create_details(self):
        run=self.exploration('scoped-party',self.a,kills=2)
        self.party_kill(run,'foreign-unit',owner='other')
        fact=self.party_kill(run,'missing-unit')
        fact.payload['events'][0]['monster'].pop('unit_id');fact.save(update_fields=['payload'])
        result=self.fetch();row=next(row for row in result['combatComparison'] if row['id']==self.a.pk)
        self.assertEqual((row['kills'],row['bossKills'],row['unclassifiedKills']),(2,0,2))
        self.assertEqual(row['monsters'],[])
        self.assertEqual(result['outcomes']['wins'],0)

    def test_kill_lookup_checks_run_owner_actor_and_party_in_both_modes(self):
        from .combat_kills import load_combat_kills
        party = self.exploration('old-party', self.a)
        Exploration.objects.filter(pk=party.pk).update(created_at=self.at-timedelta(days=90))
        self.party_kill(party, 'valid-unit')
        mismatched = self.party_kill(party, 'wrong-actor')
        mismatched.actor_id = self.b.pk
        mismatched.save(update_fields=['actor_id'])
        foreign = self.exploration('foreign-run', self.a, owner='other', departed=False)
        self.party_kill(foreign, 'wrong-owner')
        solo = self.exploration('old-solo', self.a)
        Exploration.objects.filter(pk=solo.pk).update(created_at=self.at-timedelta(days=90))
        CombatEncounter.objects.create(pk='solo-kill', owner_id='admin', actor_id=self.a.pk,
            exploration_id=solo.pk, number=1, monster={'id': 'slime'}, result={'killed': True}, ended_at=self.at)
        CombatEncounter.objects.create(pk='party-wave', owner_id='admin', actor_id=self.a.pk,
            exploration_id=party.pk, number=1, monster={'id': 'slime'}, result={'killed': True}, ended_at=self.at)
        for kwargs in ({'start': self.at-timedelta(hours=1), 'end': self.at+timedelta(hours=1)},
                       {'exploration_ids': [party.pk, solo.pk, foreign.pk]}):
            with self.subTest(kwargs=kwargs):
                kills = list(load_combat_kills('admin', actor_ids=[self.a.pk, self.b.pk], **kwargs))
                self.assertEqual({kill.identity for kill in kills}, {'party:valid-unit', 'solo:solo-kill'})
                self.assertTrue(all(kill.actor_id == self.a.pk for kill in kills))
                self.assertEqual(list(load_combat_kills('admin', actor_ids=[self.b.pk], **kwargs)), [])

    def test_world_kill_count_does_not_fetch_solo_monster_details(self):
        from .combat_kills import load_combat_kills
        solo = self.exploration('world-solo-projection', self.a)
        CombatEncounter.objects.create(pk='world-solo-kill', owner_id='admin', actor_id=self.a.pk,
            exploration_id=solo.pk, number=1, monster={'id': 'slime', 'state': 'x' * 10000},
            result={'killed': True}, ended_at=self.at)
        with CaptureQueriesContext(connection) as captured:
            kills = list(load_combat_kills('admin', actor_ids=[self.a.pk],
                start=self.at-timedelta(hours=1), end=self.at+timedelta(hours=1), include_monster=False))
        self.assertEqual([(kill.identity, kill.monster) for kill in kills], [('solo:world-solo-kill', {})])
        queries = [query['sql'].lower() for query in captured.captured_queries
                   if 'system_settings_combatencounter' in query['sql'].lower()]
        self.assertTrue(queries)
        self.assertFalse(any('"system_settings_combatencounter"."monster"' in query for query in queries))

    def test_occurrence_window_only_loads_relevant_solo_summaries(self):
        from .combat_kills import load_combat_kills

        recent = self.exploration('recent-solo-window', self.a)
        old = self.exploration('old-solo-window', self.a)
        for run, at in ((recent, self.at), (old, self.at - timedelta(days=90))):
            CombatEncounter.objects.create(pk=run.pk + ':kill', owner_id='admin', actor_id=self.a.pk,
                exploration_id=run.pk, number=1, monster={'id': 'slime'}, result={'killed': True}, ended_at=at)
        with patch('system_settings.agent_world.analytics.solo_daily.load_solo_kills', return_value=(set(), [])) as load:
            kills = list(load_combat_kills('admin', actor_ids=[self.a.pk], start=self.at - timedelta(hours=1),
                                           end=self.at + timedelta(hours=1), include_daily=True))
        self.assertEqual({kill.exploration_id for kill in kills}, {recent.pk})
        self.assertEqual(set(load.call_args.args[1]), {recent.pk})

    def test_kill_lookup_ignores_rounds_without_kills_in_both_query_modes(self):
        from .combat_kills import load_combat_kills
        run = self.exploration('mixed-party', self.a)
        kill = self.party_kill(run, 'unit-with-kill')
        for number, events in enumerate(([], [{'kind': 'damage', 'monster': {'unit_id': 'unit-without-kill'}}])):
            CombatFact.objects.create(pk=f'non-kill-{number}', owner_id='admin', actor_id=self.a.pk,
                exploration_id=run.pk, sequence=100+number, kind='round', digest='test',
                payload={'shared_event_id': kill.payload['shared_event_id'], 'events': events}, created_at=self.at)
        for kwargs in ({'start': self.at-timedelta(hours=1), 'end': self.at+timedelta(hours=1)},
                       {'exploration_ids': [run.pk]}):
            with self.subTest(kwargs=kwargs):
                with CaptureQueriesContext(connection) as captured:
                    kills = list(load_combat_kills('admin', actor_ids=[self.a.pk], **kwargs))
                self.assertEqual([item.identity for item in kills], ['party:unit-with-kill'])
                if connection.vendor == 'postgresql':
                    fact_sql = [query['sql'] for query in captured.captured_queries
                                if 'system_settings_combatfact' in query['sql'].lower()]
                    self.assertTrue(any('@>' in sql for sql in fact_sql))

    def test_postgresql_kill_projection_preserves_order_and_omits_unneeded_receipt_details(self):
        if connection.vendor != 'postgresql':
            self.skipTest('战斗回执投影仅用于 PostgreSQL')
        import json
        from django.db.models import F
        from .combat_kills import load_combat_kills
        from .combat_receipt_projection import CombatReceiptProjection

        run = self.exploration('projected-party', self.a)
        fact = self.party_kill(run, 'first-unit')
        first = fact.payload['events'][0]['monster']
        second = {**first, 'unit_id': 'second-unit', 'id': 'monster.other', 'rank': 'boss'}
        fact.payload = {
            'shared_event_id': fact.payload['shared_event_id'],
            'consumption': [{'details': 'x' * 10000}],
            'events': [
                {'kind': 'damage', 'monster': {}, 'details': 'x' * 10000},
                {'kind': 'kill', 'monster': first, 'rewards': [{'details': 'x' * 10000}]},
                {'kind': 'kill', 'monster': first, 'experience': 99},
                {'kind': 'kill', 'monster': second, 'rewards': [{'details': 'x' * 10000}]},
            ],
        }
        fact.save(update_fields=['payload'])
        receipt = CombatFact.objects.annotate(
            projected=CombatReceiptProjection(F('payload'))).values_list('projected', flat=True).get(pk=fact.pk)
        self.assertEqual(receipt, {'shared_event_id': fact.payload['shared_event_id'], 'events': [
            {'kind': 'damage', 'monster': {}},
            {'kind': 'kill', 'monster': first},
            {'kind': 'kill', 'monster': first},
            {'kind': 'kill', 'monster': second},
        ]})
        self.assertLess(len(json.dumps(receipt)), len(json.dumps(fact.payload)) // 10)
        for kwargs in ({'start': self.at-timedelta(hours=1), 'end': self.at+timedelta(hours=1)},
                       {'exploration_ids': [run.pk]}):
            with self.subTest(kwargs=kwargs):
                kills = list(load_combat_kills('admin', actor_ids=[self.a.pk], **kwargs))
                self.assertEqual([kill.identity for kill in kills], ['party:first-unit', 'party:second-unit'])
                self.assertEqual([kill.monster for kill in kills], [first, second])
                self.assertEqual([kill.sort_key[-1] for kill in kills], [1, 3])

        # Corrupt non-object events are not silently converted into valid records.
        fact.payload['events'].insert(0, None)
        fact.save(update_fields=['payload'])
        receipt = CombatFact.objects.annotate(
            projected=CombatReceiptProjection(F('payload'))).values_list('projected', flat=True).get(pk=fact.pk)
        self.assertIsNone(receipt['events'][0])
        with self.assertRaises(AttributeError):
            list(load_combat_kills('admin', actor_ids=[self.a.pk], exploration_ids=[run.pk]))

    def test_party_kills_across_shanghai_midnight_and_empty_new_day(self):
        self.at = storage_time(datetime(2026, 10, 24, 23, 59, 59, tzinfo=SHANGHAI))
        run = self.exploration('midnight-party', self.a, kills=3)
        self.party_kill(run, 'before-midnight')
        self.party_kill(run, 'at-midnight', at=self.at + timedelta(seconds=1))
        self.party_kill(run, 'after-window', at=self.at + timedelta(days=1, seconds=1))

        result = self.fetch(start_date='2026-09-26', end_date='2026-10-25')
        self.assertEqual(result['outcomes']['wins'], 2)
        self.assertEqual(len(result['daily']), 30)
        for day in ('2026-10-24', '2026-10-25', '2026-10-26'):
            self.assertEqual(self.fetch(start_date=day, end_date=day)['outcomes']['wins'], 1)
        empty = self.fetch(start_date='2026-10-27', end_date='2026-10-27')
        self.assertEqual(empty['outcomes']['wins'], 0)
        self.assertEqual(empty['daily'][0]['behaviors'], 0)

    def test_comparison_includes_profession_name(self):
        from system_settings.models import WorldProfession
        prof = WorldProfession.objects.create(name='吟游诗人')
        self.a.profession = prof
        self.a.save()
        result = self.fetch()
        row_a = next(r for r in result['comparison'] if r['id'] == self.a.pk)
        row_b = next(r for r in result['comparison'] if r['id'] == self.b.pk)
        self.assertEqual(row_a['professionName'], '吟游诗人')
        self.assertIsNone(row_b['professionName'])


class FishingAnalyticsTests(TestCase):
    setUp = AnalyticsTests.setUp
    fetch = AnalyticsTests.fetch

    def test_malformed_raw_fishing_event_returns_diagnostic_without_partial_statistics(self):
        from ..fishing.models import FishingEvent, FishingTrip

        trip = FishingTrip.objects.create(id='invalid-trip', life_item_id='invalid-trip', owner_id='admin',
            actor_id=self.a.pk, actor_name=self.a.name, departed_at=self.at, ended_at=self.at)
        event = FishingEvent.objects.create(id='invalid-trip:1', trip=trip, sequence=1, kind='cast',
                                            data={'outcome': {'kind': 'empty'}}, created_at=self.at)
        for data in ([], {'outcome': None}, {'outcome': {}, 'catch': []},
                     {'outcome': {}, 'experience': -1}):
            with self.subTest(data=data):
                FishingEvent.objects.filter(pk=event.pk).update(data=data)
                with patch('system_settings.agent_world.analytics.views.capture') as captured, self.assertLogs(
                        'system_settings.agent_world.analytics.views', level='WARNING') as logged:
                    response = self.client.get('/api/settings/agent-world/analytics/', {
                        'start_date': '2026-10-01', 'end_date': '2026-10-02', 'actor_id': self.a.pk})
                self.assertEqual(response.status_code, 409)
                self.assertIn('fishing;dur=', response.headers['Server-Timing'])
                self.assertIn('total;dur=', response.headers['Server-Timing'])
                self.assertNotIn(event.pk, response.headers['Server-Timing'])
                self.assertEqual(response.data['data']['reason'], 'invalid_fishing_statistics_source')
                self.assertIn('钓鱼记录存在异常', response.data['msg'])
                self.assertNotIn(event.pk, str(response.data))
                self.assertIn(event.pk, '\n'.join(logged.output))
                self.assertEqual(captured.call_args.kwargs['fishing_trip_id'], trip.pk)
                self.assertEqual(captured.call_args.kwargs['fishing_event_id'], event.pk)
                self.assertEqual(captured.call_args.kwargs['resource_id'], trip.pk)
                self.assertIn(event.pk, captured.call_args.kwargs['reason'])
        FishingEvent.objects.filter(pk=event.pk).update(data={'outcome': {'kind': 'empty'}})
        foreign = FishingTrip.objects.create(id='foreign-invalid-trip', life_item_id='foreign-invalid-trip',
            owner_id='other', actor_id=self.a.pk, actor_name=self.a.name, departed_at=self.at, ended_at=self.at)
        FishingEvent.objects.create(id='foreign-invalid:1', trip=foreign, sequence=1, kind='cast',
                                    data={'outcome': None}, created_at=self.at)
        self.assertEqual(self.fetch(self.a.pk)['fishingComparison'][0]['empty'], 1)

    def test_fishing_event_window_owner_filter_and_denominator(self):
        from ..fishing.models import FishingTrip, FishingEvent
        before = self.at - timedelta(days=2)
        def trip(key, owner='admin', actor=None, departed=None):
            return FishingTrip.objects.create(id=key, life_item_id=key, owner_id=owner,
                actor_id=actor or self.a.pk, actor_name='钓手', departed_at=departed or self.at, ended_at=self.at)
        old = trip('old', departed=before)
        current = trip('current', actor=self.b.pk)
        foreign = trip('foreign', owner='other')
        preparing = FishingTrip.objects.create(id='preparing', life_item_id='preparing', owner_id='admin',
            actor_id='preparing-actor', actor_name='准备中')
        def event(t, seq, kind='cast', data=None, at=None):
            FishingEvent.objects.create(id=f'{t.pk}:{seq}', trip=t, sequence=seq, kind=kind,
                data=data or {}, created_at=at or self.at)
        event(old, 1, data={'outcome': {'kind': 'fish'}, 'catch': {'king': False}, 'experience': 12})
        event(old, 2, data={'outcome': {'kind': 'escaped'}, 'experience': 2})
        event(old, 3, data={'outcome': {'kind': 'empty'}})
        event(old, 4, data={'outcome': {'kind': 'junk'}})
        event(old, 5, data={'outcome': {'kind': 'king'}})
        event(old, 6, 'duel_end', {'catch': {'king': True}, 'experience': 60})
        event(old, 7, 'duel_round', {'experience': 999})
        event(old, 8, data={'catch': {'king': False}, 'experience': 999}, at=before)
        event(foreign, 1, data={'catch': {'king': True}, 'experience': 999})
        event(current, 1, data={'outcome': {'kind': 'empty'}})
        result = self.fetch(self.a.pk)
        row, = result['fishingComparison']
        self.assertEqual((row['trips'], row['casts'], row['catches'], row['kings'], row['experience']), (0, 5, 2, 1, 74))
        self.assertEqual(row['ordinaryCatchRate'], 50)
        other, = self.fetch(self.b.pk)['fishingComparison']
        self.assertEqual(other['trips'], 1)
        self.assertIsNone(other['ordinaryCatchRate'])
        fishing = next(c for c in self.fetch()['categories'] if c['key'] == 'fishing')
        self.assertEqual(fishing['count'], 1)
        self.assertEqual(FishingTrip.objects.get(pk=preparing.pk).departed_at, None)

    def test_historical_fishing_resident_and_foreign_profile(self):
        from ..fishing.models import FishingTrip, FishingProfile
        FishingProfile.objects.create(id=self.b.pk, owner_id='other')
        LifeProfile.objects.filter(pk=self.b.pk).delete()
        FishingTrip.objects.create(id='history', life_item_id='history', owner_id='admin',
            actor_id='departed-fisher', actor_name='历史钓手', departed_at=self.at, ended_at=self.at)
        result = self.fetch()
        self.assertNotIn(self.b.pk, [r['id'] for r in result['residents']])
        historical, = self.fetch('departed-fisher')['fishingComparison']
        self.assertEqual(historical['name'], '历史钓手')
        self.assertEqual(historical['trips'], 1)
        self.assertTrue(historical['departed'])

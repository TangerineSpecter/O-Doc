from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from system_settings.models import Agent, SystemSetting, WorldAction
from .analytics.queries import is_visible_resident, visible_resident_ids
from .combat.models import CombatProfile
from .combat.reservation_models import AdventurePlanningDay, AdventureReservation
from .combat.worker import advance as combat_advance
from .execution import ENERGY_MAX, resident_stamina
from .fishing.models import FishingEvent, FishingTrip
from .fishing.queries import discovery
from .income import recompute_balances
from .settlement import reconcile_awards
from .life_models import LifeItem, LifeProfile
from .life_schedule_query import prefilter_display_window, with_display_time
from .life_time import SHANGHAI, storage_time
from .models import WorldLedger, WorldMonthSettlement
from .social_models import Moment, MomentComment, MomentLike
from .stamina_settings import SETTING_KEY, history, recovered_between


def _naive_full_replay(agents, now):
    recovery_history = history()
    previous = {agent.pk: agent.created_at for agent in agents}
    balances = dict.fromkeys(previous, ENERGY_MAX)
    actions = WorldAction.objects.filter(
        actor_id__in=balances, status='success', consumed_at__lte=now,
    ).order_by('actor_id', 'consumed_at', 'pk').values_list('actor_id', 'consumed_at', 'energy_cost')
    for actor, consumed, cost in actions:
        recovered = recovered_between(previous[actor], consumed, recovery_history)
        balances[actor] = max(Decimal('0'), min(ENERGY_MAX, balances[actor] + recovered) - cost)
        previous[actor] = max(previous[actor], consumed)
    return {
        actor: min(ENERGY_MAX, balance + recovered_between(previous[actor], now, recovery_history))
        for actor, balance in balances.items()
    }


class PerformanceOptimizationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('admin', password='local-test')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.base = datetime(2026, 10, 1, 8, 0, tzinfo=SHANGHAI)

    def test_resident_stamina_reverse_truncation_matches_full_replay(self):
        a = Agent.objects.create(name='居民甲')
        b = Agent.objects.create(name='居民乙')
        c = Agent.objects.create(name='零消耗居民')
        d = Agent.objects.create(name='单条早于创建居民')
        Agent.objects.filter(pk__in=(a.pk, b.pk, c.pk, d.pk)).update(created_at=self.base - timedelta(days=30))
        a.refresh_from_db()
        b.refresh_from_db()
        c.refresh_from_db()
        d.refresh_from_db()

        # Rate changes: 5/hr initially, 0/hr pause for 48h, then 20/hr fast recovery.
        SystemSetting.objects.update_or_create(
            pk=SETTING_KEY,
            defaults={'value': [
                {'effective_at': (self.base - timedelta(days=10)).isoformat(), 'recovery_per_hour': 0},
                {'effective_at': (self.base - timedelta(days=8)).isoformat(), 'recovery_per_hour': 20},
            ]},
        )
        rows = []
        # Pre-cutoff actions separated by > 24h full recovery before zero-rate segment.
        for i in range(6):
            rows.append(WorldAction(
                id=f'a-old-{i}', actor_id=a.pk, status='success',
                consumed_at=self.base - timedelta(days=25 - i * 2), energy_cost=Decimal('45.00'),
            ))
        # Dense chain inside zero-rate + fast recovery window, including duplicate timestamps.
        for i in range(8):
            rows.append(WorldAction(
                id=f'a-mid-{i}', actor_id=a.pk, status='success',
                consumed_at=self.base - timedelta(days=9, hours=i), energy_cost=Decimal('12.50'),
            ))
        # Same timestamp pair at recent tail.
        for j in range(3):
            rows.append(WorldAction(
                id=f'a-tail-{j}', actor_id=a.pk, status='success',
                consumed_at=self.base - timedelta(hours=2), energy_cost=Decimal('15.00'),
            ))
        # Action predating Agent.created_at with recovery from consumed_at >= ENERGY_MAX.
        rows.append(WorldAction(
            id='b-pre', actor_id=b.pk, status='success',
            consumed_at=self.base - timedelta(days=31), energy_cost=Decimal('40.00'),
        ))
        rows.append(WorldAction(
            id='b-recent', actor_id=b.pk, status='success',
            consumed_at=self.base - timedelta(minutes=30), energy_cost=Decimal('25.00'),
        ))
        # Single action predating created_at, probed only 1 hour later (never recovered to max in naive replay).
        rows.append(WorldAction(
            id='d-pre-only', actor_id=d.pk, status='success',
            consumed_at=self.base - timedelta(days=31), energy_cost=Decimal('40.00'),
        ))
        WorldAction.objects.bulk_create(rows)

        probes = (
            self.base - timedelta(days=31) + timedelta(hours=1),
            self.base - timedelta(days=9),
            self.base,
            self.base + timedelta(days=3),
        )
        for probe in probes:
            with self.subTest(probe=probe):
                self.assertEqual(resident_stamina([a, b, c, d], probe), _naive_full_replay([a, b, c, d], probe))

    def test_idle_combat_worker_skips_farm_gate_and_writes(self):
        with patch('system_settings.agent_world.farm_gate.farm_gate') as gate:
            with self.assertNumQueries(6):
                combat_advance()
            gate.assert_not_called()

    def test_recompute_balances_skips_unchanged_agents(self):
        a = Agent.objects.create(name='平衡居民')
        b = Agent.objects.create(name='变动居民')
        WorldLedger.objects.create(pk='l1', agent_id=a.pk, kind='income', amount=Decimal('15.00'))
        WorldLedger.objects.create(pk='l2', agent_id=b.pk, kind='income', amount=Decimal('25.00'))
        recompute_balances()
        WorldLedger.objects.create(pk='l3', agent_id=b.pk, kind='income', amount=Decimal('5.00'))
        with CaptureQueriesContext(connection) as queries:
            recompute_balances()
        update_sql = [q['sql'] for q in queries if q['sql'].lstrip().upper().startswith('UPDATE')]
        self.assertEqual(len(update_sql), 1, update_sql)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(b.money, a.money + Decimal('15.00'))

    def test_fishing_discovery_uses_constant_queries(self):
        trip = FishingTrip.objects.create(
            id='t1', owner_id='admin', actor_id='a1', actor_name='钓手',
            life_item_id='li1', departed_at=self.base, ended_at=self.base,
        )
        FishingEvent.objects.bulk_create([
            FishingEvent(
                id=f'fe-{i}', trip=trip, sequence=i, kind='cast',
                data={'catch': {'fish_id': f'fish.{i % 3}', 'name': f'鱼{i % 3}', 'weight': 10 + i, 'caught_at': self.base.isoformat()}},
                created_at=self.base + timedelta(seconds=i),
            )
            for i in range(1, 21)
        ])
        with CaptureQueriesContext(connection) as queries:
            result = discovery('admin')
        self.assertEqual(len(queries), 1)
        self.assertEqual(result['fish.0']['count'], 6)
        self.assertEqual(result['fish.0']['record_actor'], '钓手')

    def test_moments_list_uses_constant_queries_without_n_plus_one(self):
        def add_moments(start, count):
            Moment.objects.bulk_create([
                Moment(id=f'm-{i}', owner_id='admin', actor_id='agent-id:a1', content=f'动态{i}',
                       created_at=self.base + timedelta(minutes=i))
                for i in range(start, start + count)
            ])
            MomentLike.objects.bulk_create([
                MomentLike(id=f'ml-{i}', moment_id=f'm-{i}', actor_id='agent-id:a2', identity={'name': '赞'})
                for i in range(start, start + count)
            ])
            MomentComment.objects.bulk_create([
                MomentComment(id=f'mc-{i}', moment_id=f'm-{i}', actor_id='agent-id:a2', content='赞同')
                for i in range(start, start + count)
            ])

        # Warm up first-request user/profile resolution before measuring query count.
        self.client.get('/api/settings/agent-world/moments/')
        add_moments(0, 5)
        with CaptureQueriesContext(connection) as small_queries:
            res_small = self.client.get('/api/settings/agent-world/moments/')
        self.assertEqual(res_small.status_code, 200)
        self.assertEqual(len(res_small.data['data']['moments']), 5)

        add_moments(5, 15)
        with CaptureQueriesContext(connection) as large_queries:
            res_large = self.client.get('/api/settings/agent-world/moments/')
        self.assertEqual(res_large.status_code, 200)
        self.assertEqual(len(res_large.data['data']['moments']), 20)
        self.assertEqual(res_large.data['data']['moments'][0]['like_count'], 1)
        self.assertEqual(res_large.data['data']['moments'][0]['comment_count'], 1)
        self.assertEqual(len(small_queries), 3)
        self.assertEqual(len(large_queries), 3)

    def test_prefilter_display_window_matches_unfiltered_reservation_schedule(self):
        day_start = storage_time(datetime(2026, 10, 2, 0, 0, tzinfo=SHANGHAI))
        day_end = storage_time(datetime(2026, 10, 3, 0, 0, tzinfo=SHANGHAI))
        planning = AdventurePlanningDay.objects.create(
            pk='plan-1', owner_id='admin', day=day_start.date(),
        )
        res = AdventureReservation.objects.create(
            pk='res-1', owner_id='admin', planning_day=planning, dungeon_id='dungeon-1',
            prepare_at=day_start + timedelta(hours=1),
            starts_at=day_start + timedelta(hours=2),
            ends_at=day_start + timedelta(hours=3),
        )
        # Drifted scheduled_at outside window, but reservation prepare_at inside window.
        LifeItem.objects.create(
            pk='li-res', owner_id='admin', actor_id='a1',
            original_at=day_start - timedelta(days=2),
            scheduled_at=day_start - timedelta(days=2),
            context={'adventure_reservation_id': res.pk},
        )
        # Missing reservation reference with scheduled_at inside window.
        LifeItem.objects.create(
            pk='li-miss', owner_id='admin', actor_id='a1',
            original_at=day_start + timedelta(hours=4),
            scheduled_at=day_start + timedelta(hours=4),
            context={'adventure_reservation_id': 'missing-res'},
        )
        base = LifeItem.objects.filter(owner_id='admin')
        expected = set(with_display_time(base).filter(_display_at__gte=day_start, _display_at__lt=day_end).values_list('pk', flat=True))
        actual = set(with_display_time(prefilter_display_window(base, 'admin', day_start, day_end)).filter(
            _display_at__gte=day_start, _display_at__lt=day_end,
        ).values_list('pk', flat=True))
        self.assertEqual(actual, {'li-res', 'li-miss'})
        self.assertEqual(actual, expected)

    def test_is_visible_resident_matches_visible_resident_ids(self):
        a = Agent.objects.create(name='本账号')
        LifeProfile.objects.create(pk=a.pk, owner_id='admin')
        b = Agent.objects.create(name='他账号')
        CombatProfile.objects.create(pk=b.pk, owner_id='other')
        c = Agent.objects.create(name='未分配')
        expected = visible_resident_ids('admin')
        for actor in (a.pk, b.pk, c.pk, 'nonexistent'):
            self.assertEqual(is_visible_resident('admin', actor), actor in expected)

    def test_reconcile_awards_repairs_mismatched_ledger_agent_id(self):
        winner = Agent.objects.create(name='获奖居民')
        wrong = Agent.objects.create(name='错账居民')
        award = {'rank': 1, 'author_id': winner.pk, 'author_name': winner.name, 'amount': '50.00', 'status': 'paid'}
        WorldMonthSettlement.objects.create(
            pk='coll-1:2026-09', collection_id='coll-1', month='2026-09',
            cutoff=self.base, status='paid', awards=[award],
        )
        ledger_pk = 'prize:coll-1:2026-09:1'
        WorldLedger.objects.create(
            pk=ledger_pk, agent_id=wrong.pk, agent_name=wrong.name, kind='prize',
            amount=Decimal('50.00'), snapshot=award,
        )
        reconcile_awards()
        self.assertEqual(WorldLedger.objects.get(pk=ledger_pk).agent_id, winner.pk)

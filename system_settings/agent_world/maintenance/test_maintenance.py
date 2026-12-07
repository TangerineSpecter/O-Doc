"""Tests for ledger folding, rolling detail pruning, local cleanup, and archive_world_data command."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db.models import Sum
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from system_settings.models import Agent, AgentActivity, AgentRunRecord, SyncEntityState, WorldAction
from system_settings.sync_state import canonical_hash
from user.models import UserProfile
from ..analytics.archive import identity as analytics_identity
from ..analytics.models import ARCHIVE_VERSION, ResidentAnalyticsDay, ResidentAnalyticsWork
from ..analytics.views import AnalyticsLedgerView
from ..combat.models import CombatRuntime, EquipmentInstance
from ..execution import resident_stamina
from ..farm_models import AgentFarm, FarmOperation
from ..life_models import LifeCycle, LifeInterleavingState, LifeItem, LifeRevision
from ..life_time import SHANGHAI, local_time, storage_time
from ..market_models import MarketBatch, MarketConfig, MarketListing, MarketSession, MarketTransaction
from ..market_plan_models import MarketDispositionTask, MarketGoal, MarketNoBuy, MarketPlan, MarketTick
from ..market_sync import reconcile_market, refresh_restored_checkpoints as refresh_market_checkpoints
from ..models import WorldLedger
from .detail_archive import (
    archive_farm_operations,
    archive_life_details,
    archive_market_details,
    archive_run_records,
    archive_work_activities,
    archive_world_actions,
)
from .ledger_archive import archive_world_ledger
from .local_cleanup import cleanup_local_tables


class MaintenanceArchiveTests(TransactionTestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username='maint_user', password='pw')
        UserProfile.objects.update_or_create(user=self.user, defaults={'userid': 'maint-owner'})
        self.agent = Agent.objects.create(id='maint-actor', name='维护居民')
        self.now = local_time()
        self.old_day = self.now.date() - timedelta(days=20)
        self.very_old_day = self.now.date() - timedelta(days=40)
        self.recent_day = self.now.date() - timedelta(days=2)

        self.old_at = storage_time(datetime.combine(self.old_day, time(10, 0), SHANGHAI))
        self.very_old_at = storage_time(datetime.combine(self.very_old_day, time(10, 0), SHANGHAI))
        self.recent_at = storage_time(datetime.combine(self.recent_day, time(10, 0), SHANGHAI))
        Agent.objects.filter(pk=self.agent.pk).update(created_at=self.very_old_at)
        self.agent.refresh_from_db()
        self._seal_day(self.old_day)
        self._seal_day(self.very_old_day)

    def _seal_day(self, day):
        pk = analytics_identity('maint-owner', day)
        contribution = {'residents': {}, 'events': [], 'keyed': [], 'articles': {'authors': {}, 'senders': {}, 'rows': []},
                        'ledger': [], 'outcomes': {}, 'destinations': {}, 'wins': {}, 'notes': [],
                        'fishing': [], 'lottery': {}, 'combat': {}}
        dig = canonical_hash([ARCHIVE_VERSION, 'maint-owner', day.isoformat(), contribution])
        ResidentAnalyticsDay.objects.update_or_create(
            pk=pk, defaults={'owner_id': 'maint-owner', 'day': day, 'version': ARCHIVE_VERSION,
                             'contribution': contribution, 'digest': dig, 'sealed': True, 'sealed_at': timezone.now()},
        )
        ResidentAnalyticsWork.objects.update_or_create(
            pk=pk, defaults={'owner_id': 'maint-owner', 'day': day, 'verified_digest': dig, 'dirty': False, 'sealed': True},
        )

    def test_ledger_folding_preserves_exact_balance_and_hides_carryover_from_ledger_api(self):
        WorldLedger.objects.update_or_create(
            id='opening:maint-actor',
            defaults={'agent_id': self.agent.pk, 'agent_name': self.agent.name,
                      'kind': 'opening', 'amount': Decimal('100.00'), 'created_at': self.very_old_at},
        )
        WorldLedger.objects.create(id='old-1', agent_id=self.agent.pk, agent_name=self.agent.name,
                                   kind='post', amount=Decimal('25.35'), created_at=self.old_at,
                                   snapshot={'owner_id': 'maint-owner'})
        WorldLedger.objects.create(id='old-2', agent_id=self.agent.pk, agent_name=self.agent.name,
                                   kind='market', amount=Decimal('-10.10'), created_at=self.old_at,
                                   snapshot={'owner_id': 'maint-owner'})
        WorldLedger.objects.create(id='recent-1', agent_id=self.agent.pk, agent_name=self.agent.name,
                                   kind='post', amount=Decimal('5.00'), created_at=self.recent_at)

        before_sum = WorldLedger.objects.filter(agent_id=self.agent.pk).aggregate(t=Sum('amount'))['t']
        res = archive_world_ledger(owner='maint-owner', retention_days=14, now=self.now)
        self.assertEqual(res['rows_folded'], 2)
        after_sum = WorldLedger.objects.filter(agent_id=self.agent.pk).aggregate(t=Sum('amount'))['t']
        self.assertEqual(after_sum, before_sum)
        self.assertEqual(after_sum, Decimal('120.25'))

        carry = WorldLedger.objects.get(pk='archive_carryover:maint-actor')
        self.assertEqual(carry.kind, 'opening')
        self.assertEqual(carry.amount, Decimal('15.25'))

        factory = APIRequestFactory()
        req = factory.get('/api/settings/agent-world/analytics/ledger/', {
            'start_date': self.old_day.isoformat(), 'end_date': self.now.date().isoformat(), 'actor_id': self.agent.pk,
        })
        force_authenticate(req, user=self.user)
        resp = AnalyticsLedgerView.as_view()(req)
        self.assertEqual(resp.status_code, 200)
        ids = [item['id'] for item in resp.data['data']['items']]
        self.assertEqual(ids, ['recent-1'])
        self.assertEqual(resp.data['data']['detailArchivedBefore'], self.old_day.isoformat())

    def test_scoped_ledger_keeps_foreign_and_replayed_charges(self):
        for pk, owner, kind in (
            ('investment:trade', 'maint-owner', 'investment'),
            ('foreign', 'other-owner', 'post'),
            ('shared', '', 'post'),
        ):
            WorldLedger.objects.create(
                id=pk, agent_id=self.agent.pk, kind=kind, amount=Decimal('-5'),
                snapshot={'owner_id': owner}, created_at=self.old_at,
            )
        result = archive_world_ledger(owner='maint-owner', now=self.now)
        self.assertEqual(result['rows_folded'], 0)
        self.assertEqual(WorldLedger.objects.filter(pk__in=['investment:trade', 'foreign', 'shared']).count(), 3)

    def test_farm_archive_keeps_prefix_and_orphan_charges_used_by_a_life_item(self):
        farm = AgentFarm.objects.create(id=self.agent.pk, owner_id='maint-owner', actor_name=self.agent.name,
                                        state={'operation_keys': ['old-farm-op']})
        for pk in ('old-farm-op', 'orphan-farm-op'):
            FarmOperation.objects.create(pk=pk, farm=farm, opportunity_id=pk, created_at=self.old_at,
                                         operation={'kind': 'water'})
            WorldLedger.objects.create(pk=f'farm:{pk}', agent_id=self.agent.pk, agent_name=self.agent.name,
                                       kind='farm', amount=Decimal('-2'), created_at=self.old_at)
        LifeItem.objects.create(pk='life-active', owner_id='maint-owner', actor_id=self.agent.pk,
                                original_at=self.recent_at, scheduled_at=self.recent_at, activity='farm',
                                budget=Decimal('10'), spent=Decimal('4'),
                                context={'debit_keys': ['farm:old-farm-op', 'farm:orphan-farm-op']})

        for dry_run in (True, False):
            result = archive_farm_operations(owner='maint-owner', now=self.now, dry_run=dry_run)
            self.assertEqual((result['farm_operations_deleted'], result['ledgers_folded']), (0, 0))
        self.assertEqual(FarmOperation.objects.filter(farm=farm).count(), 2)
        self.assertEqual(WorldLedger.objects.filter(pk__in=['farm:old-farm-op', 'farm:orphan-farm-op']).count(), 2)

    def test_market_farm_life_worldaction_runrecord_activity_and_local_cleanup(self):
        # Market: old closed session+tx+coupled market:* ledger+listing vs active session+listing
        old_sess = MarketSession.objects.create(
            id='ms-old', owner_id='maint-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            status='closed', created_at=self.old_at, expires_at=self.old_at + timedelta(hours=1), ended_at=self.old_at,
        )
        MarketTransaction.objects.create(
            id='mt-old', owner_id='maint-owner', session=old_sess, actor_id=self.agent.pk,
            actor_name=self.agent.name, operation={'kind': 'sell'}, result={}, created_at=self.old_at,
        )
        WorldLedger.objects.create(
            id=f'market:mt-old:{self.agent.pk}', agent_id=self.agent.pk, agent_name=self.agent.name,
            kind='market', amount=Decimal('18.50'),
            snapshot={'owner_id': 'maint-owner', 'market_transaction_id': 'mt-old'},
            created_at=self.old_at,
        )
        active_sess = MarketSession.objects.create(
            id='ms-act', owner_id='maint-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            status='active', created_at=self.old_at, expires_at=self.now + timedelta(hours=1),
        )
        MarketTransaction.objects.create(
            id='mt-act', owner_id='maint-owner', session=active_sess, actor_id=self.agent.pk,
            actor_name=self.agent.name, operation={'kind': 'sell'}, result={}, created_at=self.old_at,
        )
        old_list = MarketListing.objects.create(
            id='ml-old', owner_id='maint-owner', seller_id=self.agent.pk, seller_name=self.agent.name,
            item={}, initial_quantity=1, remaining_quantity=0, unit_price=Decimal('10'), status='sold', created_at=self.old_at,
        )
        MarketListing.objects.filter(pk=old_list.pk).update(updated_at=self.old_at)
        MarketListing.objects.create(
            id='ml-act', owner_id='maint-owner', seller_id=self.agent.pk, seller_name=self.agent.name,
            item={}, initial_quantity=1, remaining_quantity=1, unit_price=Decimal('10'), status='active', created_at=self.old_at,
        )

        bal_before_market = WorldLedger.objects.filter(agent_id=self.agent.pk).aggregate(t=Sum('amount'))['t']
        mres = archive_market_details(owner='maint-owner', retention_days=14, now=self.now)
        self.assertEqual(mres['transactions_deleted'], 1)
        self.assertEqual(mres['ledgers_folded'], 1)
        self.assertEqual(mres['sessions_deleted'], 1)
        self.assertEqual(mres['listings_deleted'], 1)
        self.assertTrue(MarketSession.objects.filter(pk='ms-act').exists())
        self.assertTrue(MarketListing.objects.filter(pk='ml-act').exists())
        self.assertFalse(WorldLedger.objects.filter(pk=f'market:mt-old:{self.agent.pk}').exists())
        self.assertEqual(
            WorldLedger.objects.filter(agent_id=self.agent.pk).aggregate(t=Sum('amount'))['t'],
            bal_before_market,
        )

        # Farm: prune aged terminal planting_plans + prefix-archive FarmOperation & farm:* ledgers while preserving
        # validate_chain() and validate_bonus_chain() parity!
        from ..farm_quality_sync import validate_chain
        from ..farm_bonus import validate_bonus_chain
        old_day_str = self.old_day.isoformat()
        farm = AgentFarm.objects.create(
            id=self.agent.pk, owner_id='maint-owner', actor_name=self.agent.name,
            state={
                'crop_schema_version': 1,
                'planting_experience': 30,
                'yield_remainders': {'crop.wheat': '0.5'},
                'yield_bonus_keys': ['fop-old'],
                'operation_keys': ['fop-old', 'fop-active-plan'],
                'plots': [],
                'planting_plans': {
                    'plan-expired': {'id': 'plan-expired', 'day': old_day_str, 'status': 'expired'},
                    'plan-live': {'id': 'plan-live', 'day': self.now.date().isoformat(), 'status': 'active'},
                },
            },
        )
        FarmOperation.objects.create(
            id='fop-old', farm=farm, opportunity_id='o1',
            operation={'kind': 'harvest', 'targets': [1]},
            result={
                'amount': '-7.25',
                'harvested': [],
                'experience_before': 0, 'experience_gained': 30, 'experience_after': 30,
                'production_bonus': [{'sku': 'crop.wheat', 'remainder_before': '0', 'remainder_after': '0.5'}],
            },
            created_at=self.old_at,
        )
        WorldLedger.objects.create(
            id='farm:fop-old', agent_id=self.agent.pk, agent_name=self.agent.name,
            kind='farm', amount=Decimal('-7.25'), snapshot={'farm_id': farm.pk}, created_at=self.old_at,
        )
        FarmOperation.objects.create(
            id='fop-active-plan', farm=farm, opportunity_id='o2',
            operation={'kind': 'water', 'targets': [1]},
            result={'planting_plan_id': 'plan-live'}, created_at=self.old_at,
        )
        bal_before_farm = WorldLedger.objects.filter(agent_id=self.agent.pk).aggregate(t=Sum('amount'))['t']
        fres = archive_farm_operations(owner='maint-owner', retention_days=14, now=self.now)
        self.assertEqual(fres['farm_operations_deleted'], 1)
        self.assertEqual(fres['planting_plans_pruned'], 1)
        self.assertEqual(fres['ledgers_folded'], 1)
        self.assertTrue(FarmOperation.objects.filter(pk='fop-active-plan').exists())
        self.assertFalse(FarmOperation.objects.filter(pk='fop-old').exists())
        farm.refresh_from_db()
        self.assertEqual(farm.state['operation_keys'], ['fop-active-plan'])
        self.assertEqual(farm.state['yield_bonus_keys'], [])
        self.assertEqual(farm.state['archive_planting_experience'], 30)
        self.assertEqual(farm.state['archive_yield_remainders'], {'crop.wheat': '0.5'})
        self.assertNotIn('plan-expired', farm.state['planting_plans'])
        self.assertIn('plan-live', farm.state['planting_plans'])
        # Post-archive farm state strictly passes validate_chain and validate_bonus_chain!
        remaining_ops = list(FarmOperation.objects.filter(farm=farm, pk__in=farm.state['operation_keys']))
        validate_chain(farm, remaining_ops)
        validate_bonus_chain(farm.state, remaining_ops)
        self.assertEqual(
            WorldLedger.objects.filter(agent_id=self.agent.pk).aggregate(t=Sum('amount'))['t'],
            bal_before_farm,
        )

        # Life: protect LifeInterleavingState.item; delete old completed LifeItem + LifeRevision + unused LifeCycle
        old_cycle = LifeCycle.objects.create(
            id='lc-old', owner_id='maint-owner',
            starts_at=self.old_at, ends_at=self.old_at + timedelta(hours=1),
        )
        li_old = LifeItem.objects.create(
            id='li-old', owner_id='maint-owner', actor_id=self.agent.pk, cycle=old_cycle,
            original_at=self.old_at, scheduled_at=self.old_at, status='completed',
        )
        LifeRevision.objects.create(id='lr-old', item=li_old, reason='adjust', created_at=self.old_at)
        li_keep = LifeItem.objects.create(
            id='li-keep', owner_id='maint-owner', actor_id=self.agent.pk,
            original_at=self.old_at, scheduled_at=self.old_at, status='completed',
        )
        LifeItem.objects.create(
            id='li-reserved', owner_id='maint-owner', actor_id=self.agent.pk,
            original_at=self.old_at, scheduled_at=self.old_at, status='completed',
            context={'adventure_reservation_id': 'reservation'},
        )
        LifeInterleavingState.objects.create(id=self.agent.pk, owner_id='maint-owner', item=li_keep)
        lres = archive_life_details(owner='maint-owner', retention_days=14, now=self.now)
        self.assertEqual(lres['life_items_deleted'], 1)
        self.assertEqual(lres['life_revisions_deleted'], 1)
        self.assertEqual(lres['life_cycles_deleted'], 1)
        self.assertTrue(LifeItem.objects.filter(pk='li-keep').exists())
        self.assertTrue(LifeItem.objects.filter(pk='li-reserved').exists())

        # WorldAction: prune >7d while protecting photo & notification_pending and keeping stamina intact
        WorldAction.objects.create(
            id='wa-old', agent=self.agent, actor_id=self.agent.pk, status='success',
            energy_cost=Decimal('10'), consumed_at=self.old_at, effects_done=True, created_at=self.old_at,
        )
        WorldAction.objects.create(
            id='wa-recent', agent=self.agent, actor_id=self.agent.pk, status='success',
            energy_cost=Decimal('15'), consumed_at=storage_time(self.now - timedelta(minutes=5)),
            effects_done=True, created_at=storage_time(self.now - timedelta(minutes=5)),
        )
        WorldAction.objects.create(
            id='wa-photo', agent=self.agent, actor_id=self.agent.pk, status='success',
            snapshot={'photo': {'image_url': '/img.png'}}, effects_done=True, created_at=self.old_at,
        )
        WorldAction.objects.create(
            id='wa-cooking', agent=self.agent, actor_id=self.agent.pk, status='success',
            snapshot={'cooking_energy': True}, effects_done=True, created_at=self.old_at,
        )
        WorldAction.objects.create(
            id='wa-blacksmith', agent=self.agent, actor_id=self.agent.pk, status='success',
            snapshot={'blacksmith_energy': True}, effects_done=True, created_at=self.old_at,
        )
        before_stamina = resident_stamina([self.agent], self.now)[self.agent.pk]
        self.assertLess(before_stamina, Decimal('100'))
        wres = archive_world_actions(retention_days=7, now=self.now)
        self.assertEqual(wres['world_actions_deleted'], 1)
        self.assertTrue(WorldAction.objects.filter(pk='wa-recent').exists())
        self.assertTrue(WorldAction.objects.filter(pk='wa-photo').exists())
        self.assertTrue(WorldAction.objects.filter(pk='wa-cooking').exists())
        self.assertTrue(WorldAction.objects.filter(pk='wa-blacksmith').exists())
        self.assertEqual(resident_stamina([self.agent], self.now)[self.agent.pk], before_stamina)

        # AgentRunRecord: keep parent_record of retained record
        r_parent = AgentRunRecord.objects.create(id='rr-parent', task_name='t', status='success', started_at=self.old_at)
        AgentRunRecord.objects.create(id='rr-old', task_name='t', status='success', started_at=self.old_at)
        AgentRunRecord.objects.create(id='rr-selection', task_name='t', status='success', started_at=self.old_at)
        AgentRunRecord.objects.create(id='rr-child', task_name='t', status='success', parent_record=r_parent, started_at=self.recent_at)
        LifeItem.objects.filter(pk=li_keep.pk).update(context={'interleaving': {'selection_record_id': 'rr-selection'}})
        scoped = archive_run_records(owner='maint-owner', retention_days=14, now=self.now)
        self.assertTrue(scoped['skipped_shared'])
        rres = archive_run_records(retention_days=14, now=self.now)
        self.assertEqual(rres['run_records_deleted'], 1)
        self.assertTrue(AgentRunRecord.objects.filter(pk='rr-parent').exists())
        self.assertTrue(AgentRunRecord.objects.filter(pk='rr-selection').exists())

        # AgentActivity: delete only aged work; permanently preserve publication & interaction
        AgentActivity.objects.create(
            id='act-work-old', event_key='ev-w1', activity_type='work', title='工作', occurred_at=self.very_old_at,
            metadata={'owner_id': 'maint-owner'},
        )
        AgentActivity.objects.create(
            id='act-pub-old', event_key='ev-p1', activity_type='publication', title='作品', occurred_at=self.very_old_at,
        )
        AgentActivity.objects.create(
            id='act-int-old', event_key='ev-i1', activity_type='interaction', title='互动', occurred_at=self.very_old_at,
        )
        ares = archive_work_activities(owner='maint-owner', retention_days=30, now=self.now)
        self.assertEqual(ares['work_activities_deleted'], 1)
        self.assertTrue(AgentActivity.objects.filter(pk='act-pub-old').exists())
        self.assertTrue(AgentActivity.objects.filter(pk='act-int-old').exists())

        # Local tables cleanup
        MarketTick.objects.create(
            id='tick-old', owner_id='maint-owner', actor_id=self.agent.pk,
            hour=self.old_at, scheduled_at=self.old_at, status='done', created_at=self.old_at,
        )
        disp = MarketDispositionTask.objects.create(
            id='disp-old', owner_id='maint-owner', actor_id=self.agent.pk,
            sku='crop.wheat', status='done', created_at=self.old_at,
        )
        MarketDispositionTask.objects.filter(pk=disp.pk).update(updated_at=self.old_at)
        CombatRuntime.objects.create(id='orphan-run', owner_id='maint-owner', authorized=False)
        CombatRuntime.objects.create(id='combat-worker', owner_id='', authorized=False)
        loc_res = cleanup_local_tables(retention_days=7, now=self.now)
        self.assertEqual(loc_res['market_ticks_deleted'], 1)
        self.assertEqual(loc_res['disposition_tasks_deleted'], 1)
        self.assertEqual(loc_res['combat_runtimes_deleted'], 1)
        self.assertTrue(CombatRuntime.objects.filter(pk='combat-worker').exists())

        # Command smoke check: --dry-run and --apply
        out = StringIO()
        call_command('archive_world_data', '--dry-run', stdout=out)
        self.assertIn('DRY-RUN', out.getvalue())
        out2 = StringIO()
        permanent = SyncEntityState.objects.create(
            model_label='memos.memo', object_pk='permanent', is_deleted=True, content_hash='!deleted',
        )
        SyncEntityState.objects.filter(pk=permanent.pk).update(updated_at=self.very_old_at)
        call_command('archive_world_data', '--phase=sync-state', '--apply', stdout=out2)
        self.assertIn('APPLY', out2.getvalue())
        self.assertFalse(SyncEntityState.objects.filter(object_pk='wa-old').exists())
        self.assertTrue(SyncEntityState.objects.filter(pk=permanent.pk).exists())

    def test_market_archive_retires_expired_batches_trims_fishing_batch_keys_orphan_txs_plans_and_sold_nobuy(self):
        MarketConfig.objects.create(id='maint-owner', slot_count=8, seed='seed-1')
        s_old = MarketSession.objects.create(
            id='ms-batch-old', owner_id='maint-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            status='closed', created_at=self.old_at, expires_at=self.old_at + timedelta(hours=1), ended_at=self.old_at,
        )
        s_fish = MarketSession.objects.create(
            id='ms-batch-fish', owner_id='maint-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            status='closed', created_at=self.old_at, expires_at=self.old_at + timedelta(hours=1), ended_at=self.old_at,
        )
        tx_old_shop = MarketTransaction.objects.create(
            id='tx-old-shop', owner_id='maint-owner', session=s_old, actor_id=self.agent.pk, actor_name=self.agent.name,
            operation={'kind': 'buy_shop', 'batch_id': 'batch-old', 'slot_id': 's1'},
            result={'sku': 'seed.wheat', 'quantity': 2, 'total': '4.00'},
            created_at=self.old_at,
        )
        tx_fish_bait = MarketTransaction.objects.create(
            id='tx-fish-bait', owner_id='maint-owner', session=s_fish, actor_id=self.agent.pk, actor_name=self.agent.name,
            operation={'kind': 'buy_shop', 'batch_id': 'batch-fish-old', 'slot_id': 'bait-1'},
            result={'fishing_sku': 'bait.worm', 'quantity': 3, 'total': '6.00'},
            created_at=self.old_at,
        )
        tx_mixed_seed = MarketTransaction.objects.create(
            id='tx-mixed-seed', owner_id='maint-owner', session=s_old, actor_id=self.agent.pk, actor_name=self.agent.name,
            operation={'kind': 'buy_shop', 'batch_id': 'batch-fish-old', 'slot_id': 's2'},
            result={'sku': 'seed.corn', 'quantity': 1, 'total': '2.00'},
            created_at=self.old_at,
        )
        tx_orphan = MarketTransaction.objects.create(
            id='tx-orphan-list', owner_id='maint-owner', session=s_old, actor_id=self.agent.pk, actor_name=self.agent.name,
            operation={'kind': 'buy_listing', 'listing_id': 'deleted-listing-pre-v176'},
            result={'quantity': 1, 'total': '10.00'},
            created_at=self.old_at,
        )
        MarketBatch.objects.create(
            id='batch-old', owner_id='maint-owner',
            starts_at=self.old_at, expires_at=self.old_at + timedelta(hours=1),
            feed_price=Decimal('1.00'), purchase_keys=[tx_old_shop.pk],
        )
        MarketBatch.objects.create(
            id='batch-fish-old', owner_id='maint-owner',
            starts_at=self.old_at + timedelta(hours=1), expires_at=self.old_at + timedelta(hours=2),
            feed_price=Decimal('1.00'),
            supplies=[{'id': 'bait-1', 'sku': 'bait.worm'}],
            purchase_keys=[tx_fish_bait.pk, tx_mixed_seed.pk],
        )
        old_plan = MarketPlan.objects.create(
            id='mp-old', owner_id='maint-owner', actor_id=self.agent.pk, plan_date=self.old_day,
        )
        MarketGoal.objects.create(
            id='mg-old', owner_id='maint-owner', actor_id=self.agent.pk, plan=old_plan, kind='shop', sku='seed.wheat',
        )
        recent_plan = MarketPlan.objects.create(
            id='mp-recent', owner_id='maint-owner', actor_id=self.agent.pk, plan_date=self.recent_day,
        )
        MarketGoal.objects.create(
            id='mg-recent', owner_id='maint-owner', actor_id=self.agent.pk, plan=recent_plan, kind='shop', sku='seed.wheat',
        )
        sample_rules = {'slot': 'weapon', 'grip': 'one_handed', 'jobs': ['adventurer'], 'required_level': 1}
        eq_live = EquipmentInstance.objects.create(
            id='eq-live', owner_id='maint-owner', actor_id=self.agent.pk, catalog_id='combat-test',
            template_id='tpl.sword', snapshot={'slot': 'weapon', 'name': '铁剑'}, rules=sample_rules, sold=False,
        )
        eq_sold = EquipmentInstance.objects.create(
            id='eq-sold', owner_id='maint-owner', actor_id=self.agent.pk, catalog_id='combat-test',
            template_id='tpl.shield', snapshot={'slot': 'offhand', 'name': '旧盾'}, rules=sample_rules, sold=True,
        )
        MarketNoBuy.objects.create(
            id='nb-live', owner_id='maint-owner', actor_id=self.agent.pk, equipment_id=eq_live.pk,
        )
        MarketNoBuy.objects.create(
            id='nb-sold', owner_id='maint-owner', actor_id=self.agent.pk, equipment_id=eq_sold.pk,
        )
        refresh_market_checkpoints()

        mres = archive_market_details(owner='maint-owner', retention_days=14, now=self.now)
        self.assertEqual(mres['batches_deleted'], 1)
        self.assertEqual(mres['transactions_deleted'], 3)
        self.assertEqual(mres['sessions_deleted'], 1)
        self.assertEqual(mres['plans_deleted'], 1)
        self.assertEqual(mres['goals_deleted'], 1)
        self.assertFalse(MarketBatch.objects.filter(pk='batch-old').exists())
        self.assertTrue(MarketBatch.objects.filter(pk='batch-fish-old').exists())
        self.assertEqual(MarketBatch.objects.get(pk='batch-fish-old').purchase_keys, [tx_fish_bait.pk])
        self.assertFalse(MarketTransaction.objects.filter(pk__in=[tx_old_shop.pk, tx_mixed_seed.pk, tx_orphan.pk]).exists())
        self.assertTrue(MarketTransaction.objects.filter(pk=tx_fish_bait.pk).exists())
        self.assertFalse(MarketSession.objects.filter(pk=s_old.pk).exists())
        self.assertTrue(MarketSession.objects.filter(pk=s_fish.pk).exists())
        self.assertFalse(MarketPlan.objects.filter(pk=old_plan.pk).exists())
        self.assertFalse(MarketGoal.objects.filter(pk='mg-old').exists())
        self.assertTrue(MarketPlan.objects.filter(pk=recent_plan.pk).exists())
        self.assertTrue(MarketGoal.objects.filter(pk='mg-recent').exists())

        lres = cleanup_local_tables(retention_days=7, now=self.now)
        self.assertEqual(lres['orphan_no_buy_deleted'], 1)
        self.assertTrue(MarketNoBuy.objects.filter(pk='nb-live').exists())
        self.assertFalse(MarketNoBuy.objects.filter(pk='nb-sold').exists())

        # Post-archive market integrity and cross-table references strictly pass reconcile_market().
        reconcile_market()

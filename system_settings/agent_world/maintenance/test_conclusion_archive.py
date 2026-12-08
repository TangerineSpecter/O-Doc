"""Regression tests for Phase 2 conclusion-first archiving, cold JSONL.gz export, and strict sync reconciliation."""
from datetime import datetime, time, timedelta
from decimal import Decimal
import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from django.utils import timezone

from anthology.models import Anthology
from article.models import Article
from article.post_sources import post_sources
from system_settings.models import Agent, SyncEntityState, WorldAction
from system_settings.sync_state import canonical_hash
from user.models import UserProfile
from ..alchemy_catalog import DEFAULT_RULES as ALCHEMY_DEFAULT_RULES
from ..alchemy_models import AlchemyCatalog, AlchemyIntegrity, AlchemyOperation, AlchemySkill
from ..alchemy_queries import overview as alchemy_overview, recipes as alchemy_recipes
from ..alchemy_sync import checkpoint as checkpoint_alchemy, reconcile_alchemy
from ..analytics.archive import identity as analytics_identity
from ..analytics.models import ARCHIVE_VERSION, ResidentAnalyticsDay, ResidentAnalyticsWork
from ..blacksmith_catalog import DEFAULT_RULES as BLACKSMITH_DEFAULT_RULES
from ..blacksmith_integrity import database_data as blacksmith_database_data
from ..blacksmith_models import BlacksmithCatalog, BlacksmithGoal, BlacksmithIntegrity, BlacksmithOperation
from ..blacksmith_queries import overview as blacksmith_overview
from ..blacksmith_sync import checkpoint as checkpoint_blacksmith, validate_source as validate_blacksmith
from ..combat.deep_archive import archive_combat_history
from ..cooking_catalog import DEFAULT_RULES as COOKING_DEFAULT_RULES
from ..cooking_models import CookingCatalog, CookingIntegrity, CookingOperation, CookingSkill
from ..cooking_queries import recipes as cooking_recipes
from ..cooking_sync import checkpoint as checkpoint_cooking, reconcile_cooking
from ..fishing.archive import archive_fishing_history
from ..fishing.catalog import builtin as fishing_builtin_rules
from ..fishing.models import FishingCatalog, FishingConfig, FishingIntegrity, FishingProfile
from ..fishing.sync import (
    checkpoint_all as checkpoint_fishing,
    database_data as fishing_database_data,
    validate_source as validate_fishing_source,
)
from ..life_models import LifeConfig, LifeItem, LifeProfile
from ..life_sync import checkpoint_all as checkpoint_life
from ..life_time import SHANGHAI, local_time, storage_time
from ..market_models import MarketBatch, MarketConfig, MarketListing, MarketSession, MarketTransaction
from ..market_sync import reconcile_market, refresh_restored_checkpoints as refresh_market_checkpoints
from ..models import WorldChange, WorldIncomeConfig, WorldLedger, WorldMonthSettlement
from ..social_models import SocialConfig, SocialEvent, SocialInbox, SocialOpportunity, SocialRelation
from ..social_sync import checkpoint_all as checkpoint_social, reconcile_social
from ..travel_models import AgentInventoryItem
from .detail_archive import archive_life_details, archive_market_details, archive_world_actions
from .social_archive import archive_social_history, archive_world_changes
from .sync_state_prune import delete_with_sync_state
from .workshop_archive import (
    archive_alchemy_operations,
    archive_blacksmith_operations,
    archive_cooking_operations,
)


class ConclusionArchiveTests(TransactionTestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username='concl_user', password='pw')
        UserProfile.objects.update_or_create(user=self.user, defaults={'userid': 'concl-owner'})
        self.agent = Agent.objects.create(id='concl-actor', name='归档居民')
        self.peer = Agent.objects.create(id='concl-peer', name='对手居民')
        self.now = local_time()
        self.old_day = self.now.date() - timedelta(days=10)
        self.recent_day = self.now.date() - timedelta(days=1)
        self.old_at = storage_time(datetime.combine(self.old_day, time(10, 0), SHANGHAI))
        self.recent_at = storage_time(datetime.combine(self.recent_day, time(10, 0), SHANGHAI))
        self._seal_day(self.old_day)

    def _seal_day(self, day):
        pk = analytics_identity('concl-owner', day)
        contribution = {
            'residents': {}, 'events': [], 'keyed': [],
            'articles': {'authors': {}, 'senders': {}, 'rows': []},
            'ledger': [], 'outcomes': {}, 'destinations': {}, 'wins': {},
            'notes': [], 'fishing': [], 'lottery': {}, 'combat': {},
        }
        dig = canonical_hash([ARCHIVE_VERSION, 'concl-owner', day.isoformat(), contribution])
        ResidentAnalyticsDay.objects.update_or_create(
            pk=pk, defaults={
                'owner_id': 'concl-owner', 'day': day, 'version': ARCHIVE_VERSION,
                'contribution': contribution, 'digest': dig, 'sealed': True, 'sealed_at': timezone.now(),
            },
        )
        ResidentAnalyticsWork.objects.update_or_create(
            pk=pk, defaults={
                'owner_id': 'concl-owner', 'day': day, 'verified_digest': dig, 'dirty': False, 'sealed': True,
            },
        )

    def test_cold_archive_writes_valid_gzipped_jsonl_before_deletion(self):
        action = WorldAction.objects.create(
            id='wa-cold-1', agent=self.agent, actor_id=self.agent.pk,
            status='success', effects_done=True, created_at=self.old_at,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {'ODOC_ARCHIVE_COLD_EXPORT': '1', 'ODOC_ARCHIVE_COLD_DIR': tmpdir}):
                deleted = delete_with_sync_state(WorldAction, [action.pk], cold_domain='world_action')
            self.assertEqual(deleted, 1)
            self.assertFalse(WorldAction.objects.filter(pk=action.pk).exists())
            self.assertFalse(SyncEntityState.objects.filter(object_pk=action.pk).exists())
            files = list((Path(tmpdir) / 'world_action').glob('*.jsonl.gz'))
            self.assertEqual(len(files), 1)
            with gzip.open(files[0], 'rt', encoding='utf-8') as fh:
                rows = [json.loads(line) for line in fh if line.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['model'], 'system_settings.worldaction')
            self.assertEqual(rows[0]['pk'], 'wa-cold-1')

    def test_fishing_market_trades_and_batches_fold_into_fishing_archive_and_pass_strict_sync(self):
        cat = FishingCatalog.objects.create(id='fish-cat-1', rules=fishing_builtin_rules())
        FishingConfig.objects.create(id='concl-owner', catalog=cat, enabled=True)
        FishingProfile.objects.create(id=self.agent.pk, owner_id='concl-owner', experience=0)
        FishingProfile.objects.create(id=self.peer.pk, owner_id='concl-owner', experience=0)
        MarketConfig.objects.create(id='concl-owner', slot_count=8, seed='fish-seed')
        LifeConfig.objects.create(id='concl-owner', settings={})
        LifeProfile.objects.create(id=self.agent.pk, owner_id='concl-owner')

        sess = MarketSession.objects.create(
            id='ms-fish-fold', owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            status='closed', created_at=self.old_at, expires_at=self.old_at + timedelta(hours=1), ended_at=self.old_at,
        )
        tx_buy_bait = MarketTransaction.objects.create(
            id='tx-bait-1', owner_id='concl-owner', session=sess, actor_id=self.agent.pk, actor_name=self.agent.name,
            operation={'kind': 'buy_shop', 'batch_id': 'batch-fish-fold', 'slot_id': 'slot-worm'},
            result={'fishing_sku': 'bait.worm', 'quantity': 5, 'total': '5.00',
                    'deltas': [{'actor_id': self.agent.pk, 'amount': '-5.00'}]},
            created_at=self.old_at,
        )
        WorldLedger.objects.create(
            id=f'market:{tx_buy_bait.pk}:{self.agent.pk}', agent_id=self.agent.pk, agent_name=self.agent.name,
            kind='market', amount=Decimal('-5.00'), created_at=self.old_at,
            snapshot={'market_transaction_id': tx_buy_bait.pk},
        )
        MarketBatch.objects.create(
            id='batch-fish-fold', owner_id='concl-owner',
            starts_at=self.old_at, expires_at=self.old_at + timedelta(hours=1),
            feed_price=Decimal('1.00'),
            supplies=[{'id': 'slot-worm', 'sku': 'bait.worm'}],
            purchase_keys=[tx_buy_bait.pk],
        )
        # Surviving inventory holds the 5 worms (without pinning market_trade_id, e.g. merged/stacked lot).
        AgentInventoryItem.objects.create(
            id='inv-worms', owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            name='蚯蚓', quantity=5, source={'sku': 'bait.worm'},
        )
        # Closed fish.* listing with 0 remaining quantity + an archived fishing LifeItem with no FishingTrip.
        closed_fish_listing = MarketListing.objects.create(
            id='list-fish-old', owner_id='concl-owner', seller_id=self.agent.pk, seller_name=self.agent.name,
            item={'quantity': 0, 'source': {'sku': 'fish.carp'}},
            initial_quantity=1, remaining_quantity=0, unit_price=Decimal('8.00'),
            status='withdrawn', operation_keys=[], created_at=self.old_at,
        )
        MarketListing.objects.filter(pk=closed_fish_listing.pk).update(updated_at=self.old_at)
        LifeItem.objects.create(
            id='li-fish-done', owner_id='concl-owner', actor_id=self.agent.pk, activity='fishing',
            original_at=self.old_at, scheduled_at=self.old_at, status='completed',
        )
        checkpoint_life()
        refresh_market_checkpoints()
        checkpoint_fishing()
        validate_fishing_source(fishing_database_data())

        mres = archive_market_details(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(mres['transactions_deleted'], 1)
        self.assertEqual(mres['batches_deleted'], 1)
        self.assertEqual(mres['listings_deleted'], 1)
        self.assertEqual(mres['sessions_deleted'], 1)
        self.assertEqual(mres['ledgers_folded'], 1)
        self.assertFalse(MarketBatch.objects.filter(pk='batch-fish-fold').exists())
        self.assertFalse(MarketTransaction.objects.filter(pk=tx_buy_bait.pk).exists())
        self.assertFalse(MarketListing.objects.filter(pk=closed_fish_listing.pk).exists())

        lres = archive_life_details(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(lres['life_items_deleted'], 1)
        self.assertFalse(LifeItem.objects.filter(pk='li-fish-done').exists())

        fi = FishingIntegrity.objects.get(pk='concl-owner')
        self.assertEqual(fi.archived[self.agent.pk]['stock'], {'bait.worm': 5})
        reconcile_market()
        validate_fishing_source(fishing_database_data())

    def test_cooking_and_alchemy_archive_preserve_experience_counts_and_pass_strict_reconcile(self):
        # Cooking setup: 2 operations (1 aged sealed 0->10, 1 recent 10->20)
        CookingCatalog.objects.create(id='concl-owner', rules=COOKING_DEFAULT_RULES)
        cook_recipe = next(iter(COOKING_DEFAULT_RULES))
        cook_rule = COOKING_DEFAULT_RULES[cook_recipe]
        cook_exp = int(cook_rule['experience'])
        cook_cost = Decimal(str(cook_rule['energy_cost']))
        CookingSkill.objects.create(
            id=self.agent.pk, owner_id='concl-owner', actor_name=self.agent.name, experience=cook_exp * 2,
        )
        WorldAction.objects.create(
            id='cook-opp-old', agent=self.agent, actor_id=self.agent.pk, status='success',
            snapshot={'cooking': True, 'owner_id': 'concl-owner'}, effects_done=True, created_at=self.old_at,
        )
        WorldAction.objects.create(
            id='cook-opp-recent', agent=self.agent, actor_id=self.agent.pk, status='success',
            snapshot={'cooking': True, 'owner_id': 'concl-owner'}, effects_done=True, created_at=self.recent_at,
        )
        for op_id, opp_id, at, exp_before in (
            ('cook-op-1', 'cook-opp-old', self.old_at, 0),
            ('cook-op-2', 'cook-opp-recent', self.recent_at, cook_exp),
        ):
            CookingOperation.objects.create(
                id=op_id, owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
                opportunity_id=opp_id, recipe_id=cook_recipe,
                snapshot={'experience': cook_exp, 'energy_cost': str(cook_cost)},
                result={'experience_before': exp_before, 'experience_gained': cook_exp, 'experience_after': exp_before + cook_exp},
                reason='测试烹饪', created_at=at,
            )
            WorldAction.objects.create(
                id=hashlib.sha256(f'cooking-energy:{op_id}'.encode()).hexdigest(),
                agent=self.agent, actor_id=self.agent.pk, status='success',
                energy_cost=cook_cost, consumed_at=at, effects_done=True,
                snapshot={'cooking_energy': True, 'owner_id': 'concl-owner'},
                result={'operation_id': op_id}, created_at=at,
            )
        checkpoint_cooking('concl-owner')
        reconcile_cooking()

        cres = archive_cooking_operations(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(cres['operations_deleted'], 1)
        self.assertEqual(cres['actions_deleted'], 2)
        self.assertFalse(CookingOperation.objects.filter(pk='cook-op-1').exists())
        self.assertTrue(CookingOperation.objects.filter(pk='cook-op-2').exists())
        self.assertFalse(WorldAction.objects.filter(pk='cook-opp-old').exists())
        self.assertTrue(WorldAction.objects.filter(pk='cook-opp-recent').exists())
        reconcile_cooking()
        rec_row = next(r for r in cooking_recipes('concl-owner', self.agent) if r['id'] == cook_recipe)
        self.assertEqual(rec_row['times_made'], 2)

        # Alchemy setup: verify archived baseline & overview bottles_made + reconcile_alchemy
        AlchemyCatalog.objects.create(id='concl-owner', rules=ALCHEMY_DEFAULT_RULES)
        alch_recipe = next(iter(ALCHEMY_DEFAULT_RULES))
        alch_rule = ALCHEMY_DEFAULT_RULES[alch_recipe]
        alch_cost = Decimal(str(alch_rule['energy_cost']))
        AlchemySkill.objects.create(
            id=self.agent.pk, owner_id='concl-owner', actor_name=self.agent.name, experience=20,
        )
        WorldAction.objects.create(
            id='alch-opp-old', agent=self.agent, actor_id=self.agent.pk, status='success',
            snapshot={'alchemy': True, 'owner_id': 'concl-owner'}, effects_done=True, created_at=self.old_at,
        )
        AlchemyOperation.objects.create(
            id='alch-op-1', owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            opportunity_id='alch-opp-old', recipe_id=alch_recipe,
            snapshot={'energy_cost': str(alch_cost)},
            result={'experience_before': 0, 'experience_gained': 20, 'experience_after': 20},
            reason='测试炼金', created_at=self.old_at,
        )
        WorldAction.objects.create(
            id=hashlib.sha256(b'alchemy-energy:alch-op-1').hexdigest(),
            agent=self.agent, actor_id=self.agent.pk, status='success',
            energy_cost=alch_cost, consumed_at=self.old_at, effects_done=True,
            snapshot={'alchemy_energy': True, 'owner_id': 'concl-owner'},
            result={'operation_id': 'alch-op-1'}, created_at=self.old_at,
        )
        checkpoint_alchemy('concl-owner')

        ares = archive_alchemy_operations(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(ares['operations_deleted'], 1)
        self.assertEqual(ares['actions_deleted'], 2)
        self.assertFalse(AlchemyOperation.objects.filter(pk='alch-op-1').exists())
        reconcile_alchemy()
        self.assertEqual(alchemy_overview('concl-owner', self.agent.pk)['bottles_made'], 1)
        alch_row = next(r for r in alchemy_recipes('concl-owner', self.agent) if r['id'] == alch_recipe)
        self.assertEqual(alch_row['times_made'], 1)

    def test_blacksmith_archive_retires_unlocked_group_preserves_counts_and_protects_active_goals(self):
        BlacksmithCatalog.objects.create(id='concl-owner', version=1, rules=BLACKSMITH_DEFAULT_RULES)
        recipe_id = next(iter(BLACKSMITH_DEFAULT_RULES))
        band_id = recipe_id.split(':', 1)[0]
        # Completed unlocked v2 activity (no surviving CombatFact forge row).
        act_done = 'bs-act-done'
        goal_done_id = hashlib.sha256(f'blacksmith-goal:concl-owner:{self.agent.pk}:{act_done}:1:0'.encode()).hexdigest()
        op_id = f'{act_done}:0'
        WorldAction.objects.create(
            id=act_done, agent=self.agent, actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={
                'blacksmith': True, 'owner_id': 'concl-owner', 'version': 2, 'manual': False,
                'life_item_id': '', 'phase': 'done', 'cursor': 1, 'current': {},
                'goal_sequence': 2, 'registered_count': 1, 'remaining_registrations': 0,
                'decisions': [
                    {'phase': 'goal_count', 'scene': 'blacksmith_goal_count', 'piece_index': 0, 'choice': '1', 'source': 'model', 'reason': ''},
                    {'phase': 'band', 'scene': 'blacksmith_level_band', 'piece_index': 0, 'choice': band_id, 'source': 'model', 'reason': ''},
                    {'phase': 'slot', 'scene': 'blacksmith_slot', 'piece_index': 0, 'choice': recipe_id, 'source': 'model', 'reason': ''},
                    {'phase': 'type', 'scene': 'blacksmith_type', 'piece_index': 0, 'choice': 'tpl.sword', 'source': 'model', 'reason': '', 'goal_id': goal_done_id},
                ],
            },
            created_at=self.old_at,
        )
        BlacksmithGoal.objects.create(
            id=goal_done_id, owner_id='concl-owner', actor_id=self.agent.pk,
            recipe_id=recipe_id, template_id='tpl.sword', status='completed', operation_id=op_id,
            created_at=self.old_at,
        )
        BlacksmithOperation.objects.create(
            id=op_id, owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            opportunity_id=act_done, piece_index=0, recipe_id=recipe_id,
            snapshot={'catalog_id': 'c1', 'template_id': 'tpl.sword', 'materials': []},
            result={'goal_id': goal_done_id}, reason='打造完成', created_at=self.old_at,
        )
        WorldAction.objects.create(
            id=hashlib.sha256(f'blacksmith-energy:{op_id}'.encode()).hexdigest(),
            agent=self.agent, actor_id=self.agent.pk, status='success', energy_cost=Decimal('2'),
            consumed_at=self.old_at, effects_done=True,
            snapshot={'blacksmith_energy': True, 'owner_id': 'concl-owner'},
            result={'operation_id': op_id}, created_at=self.old_at,
        )

        # Activity that registered a still-active goal must stay protected!
        act_keep = 'bs-act-active-goal'
        goal_active_id = hashlib.sha256(f'blacksmith-goal:concl-owner:{self.agent.pk}:{act_keep}:1:0'.encode()).hexdigest()
        WorldAction.objects.create(
            id=act_keep, agent=self.agent, actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={
                'blacksmith': True, 'owner_id': 'concl-owner', 'version': 2, 'manual': False,
                'life_item_id': '', 'phase': 'done', 'cursor': 0, 'current': {},
                'goal_sequence': 2, 'registered_count': 1, 'remaining_registrations': 0,
                'decisions': [
                    {'phase': 'goal_count', 'scene': 'blacksmith_goal_count', 'piece_index': 0, 'choice': '1', 'source': 'model', 'reason': ''},
                    {'phase': 'band', 'scene': 'blacksmith_level_band', 'piece_index': 0, 'choice': band_id, 'source': 'model', 'reason': ''},
                    {'phase': 'slot', 'scene': 'blacksmith_slot', 'piece_index': 0, 'choice': recipe_id, 'source': 'model', 'reason': ''},
                    {'phase': 'type', 'scene': 'blacksmith_type', 'piece_index': 0, 'choice': 'tpl.sword', 'source': 'model', 'reason': '', 'goal_id': goal_active_id},
                ],
            },
            created_at=self.old_at,
        )
        BlacksmithGoal.objects.create(
            id=goal_active_id, owner_id='concl-owner', actor_id=self.agent.pk,
            recipe_id=recipe_id, template_id='tpl.sword', status='active', operation_id='',
            created_at=self.old_at,
        )
        checkpoint_blacksmith('concl-owner')

        bres = archive_blacksmith_operations(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(bres['operations_deleted'], 1)
        self.assertEqual(bres['goals_deleted'], 1)
        self.assertEqual(bres['actions_deleted'], 2)
        self.assertFalse(BlacksmithOperation.objects.filter(pk=op_id).exists())
        self.assertFalse(BlacksmithGoal.objects.filter(pk=goal_done_id).exists())
        self.assertFalse(WorldAction.objects.filter(pk=act_done).exists())
        self.assertTrue(WorldAction.objects.filter(pk=act_keep).exists())
        self.assertTrue(BlacksmithGoal.objects.filter(pk=goal_active_id).exists())

        # Strict blacksmith source validation passes after retirement!
        validate_blacksmith(blacksmith_database_data('concl-owner'))
        ov = blacksmith_overview('concl-owner', None)
        rec = next(r for r in ov['recipes'] if r['id'] == recipe_id)
        self.assertEqual(rec['times_made'], 1)

    def test_social_and_world_change_archive_preserve_relations_theatre_pairs_and_unsettled_months(self):
        SocialConfig.objects.create(id='concl-owner')
        rel = SocialRelation.objects.create(
            id='rel-1', owner_id='concl-owner', actor_id=self.agent.pk, counterpart_id=self.peer.pk,
            affinity=42, familiarity=30, band='友好',
        )
        opp_old = SocialOpportunity.objects.create(
            id='sopp-old', owner_id='concl-owner', actor_id=self.agent.pk, business_date=self.old_day,
            status='completed', created_at=self.old_at,
        )
        SocialOpportunity.objects.filter(pk=opp_old.pk).update(updated_at=self.old_at)
        SocialOpportunity.objects.create(
            id='sopp-pending', owner_id='concl-owner', actor_id=self.agent.pk, business_date=self.old_day,
            status='pending', created_at=self.old_at,
        )
        inbox_old = SocialInbox.objects.create(
            id='sinb-old', owner_id='concl-owner', target_id=self.agent.pk, source_id='src-1',
            status='handled', created_at=self.old_at,
        )
        SocialInbox.objects.filter(pk=inbox_old.pk).update(updated_at=self.old_at)
        SocialInbox.objects.create(
            id='sinb-pending', owner_id='concl-owner', target_id=self.agent.pk, source_id='src-2',
            status='pending', created_at=self.old_at,
        )
        # Non-theatre pair aged event -> retires
        SocialEvent.objects.create(
            id='sev-old', owner_id='concl-owner', actor_id=self.agent.pk, counterpart_id=self.peer.pk,
            source_key='like:1', category='like', created_at=self.old_at,
        )
        # Theatre-touched pair -> BOTH normal and theatre events stay protected!
        SocialEvent.objects.create(
            id='sev-theatre-peer-normal', owner_id='concl-owner', actor_id=self.peer.pk, counterpart_id=self.agent.pk,
            source_key='like:2', category='like', created_at=self.old_at,
        )
        SocialEvent.objects.create(
            id='sev-theatre', owner_id='concl-owner', actor_id=self.peer.pk, counterpart_id=self.agent.pk,
            source_key='theatre:t1', category='agreement', created_at=self.old_at,
        )
        checkpoint_social()

        sres = archive_social_history(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(sres['opportunities_deleted'], 1)
        self.assertEqual(sres['inbox_deleted'], 1)
        self.assertEqual(sres['events_deleted'], 1)
        self.assertTrue(SocialRelation.objects.filter(pk=rel.pk).exists())
        self.assertFalse(SocialEvent.objects.filter(pk='sev-old').exists())
        self.assertTrue(SocialEvent.objects.filter(pk='sev-theatre-peer-normal').exists())
        self.assertTrue(SocialEvent.objects.filter(pk='sev-theatre').exists())
        reconcile_social()

        # WorldChange pruning respects monthly settlements.
        local_now = local_time(self.now)
        prev_month_dt = storage_time(datetime(local_now.year, local_now.month, 1, 0, 0, tzinfo=SHANGHAI) - timedelta(days=5))
        prev_month_str = local_time(prev_month_dt).strftime('%Y-%m')
        coll = Anthology.objects.create(coll_id='agent-coll-1', title='广场', type='agent', is_valid=True)
        WorldIncomeConfig.objects.create(id='inc-1', effective_at=prev_month_dt, enabled=True, prize_enabled=True)
        WorldMonthSettlement.objects.create(
            id=f'{coll.coll_id}:{prev_month_str}', collection_id=coll.coll_id,
            month=prev_month_str, cutoff=storage_time(datetime(local_now.year, local_now.month, 1, 0, 0, tzinfo=SHANGHAI)),
            status='paid',
        )
        wc_old = WorldChange.objects.create(
            kind='post', object_id='post-old',
            payload={'post_id': 'post-old', 'created_at': prev_month_dt.isoformat()},
        )
        WorldChange.objects.filter(pk=wc_old.pk).update(occurred_at=prev_month_dt)
        wc_curr = WorldChange.objects.create(
            kind='post', object_id='post-curr',
            payload={'post_id': 'post-curr', 'created_at': self.now.isoformat()},
        )
        WorldChange.objects.filter(pk=wc_curr.pk).update(occurred_at=storage_time(self.now))

        wres = archive_world_changes(now=self.now)
        self.assertEqual(wres['world_changes_deleted'], 1)
        self.assertFalse(WorldChange.objects.filter(pk=wc_old.pk).exists())
        self.assertTrue(WorldChange.objects.filter(pk=wc_curr.pk).exists())

    def test_dry_run_skips_farm_gate_lock(self):
        from .local_cleanup import cleanup_local_tables
        with patch('system_settings.agent_world.farm_gate.farm_gate', side_effect=AssertionError('dry_run不应抢锁')):
            archive_market_details(owner='concl-owner', dry_run=True, now=self.now)
            archive_cooking_operations(owner='concl-owner', dry_run=True, now=self.now)
            archive_alchemy_operations(owner='concl-owner', dry_run=True, now=self.now)
            archive_blacksmith_operations(owner='concl-owner', dry_run=True, now=self.now)
            archive_social_history(owner='concl-owner', dry_run=True, now=self.now)
            archive_world_changes(dry_run=True, now=self.now)
            archive_fishing_history(owner='concl-owner', dry_run=True)
            archive_combat_history(owner='concl-owner', dry_run=True, now=self.now)
            cleanup_local_tables(dry_run=True, now=self.now)

    def test_stale_unlisted_nobuy_and_aged_retained_life_revisions_are_pruned_safely(self):
        from ..combat.models import CombatProfile, EquipmentInstance
        from ..life_models import LifeRevision
        from ..life_sync import reconcile_life
        from ..market_plan_models import MarketNoBuy
        from .local_cleanup import cleanup_local_tables

        MarketConfig.objects.create(id='concl-owner', slot_count=8, seed='nb-seed')
        LifeConfig.objects.create(id='concl-owner', settings={})
        LifeProfile.objects.create(id=self.agent.pk, owner_id='concl-owner')
        CombatProfile.objects.create(id=self.peer.pk, owner_id='concl-owner', actor_name=self.peer.name, catalog_id='c1')
        sample_rules = {'slot': 'weapon', 'grip': 'one_handed', 'jobs': ['adventurer'], 'required_level': 1}
        eq_active = EquipmentInstance.objects.create(
            id='eq-active-list', owner_id='concl-owner', actor_id=self.peer.pk, catalog_id='c1',
            template_id='tpl.sword', snapshot={'slot': 'weapon'}, rules=sample_rules, sold=False,
        )
        eq_unlisted = EquipmentInstance.objects.create(
            id='eq-unlisted-old', owner_id='concl-owner', actor_id=self.peer.pk, catalog_id='c1',
            template_id='tpl.axe', snapshot={'slot': 'weapon'}, rules=sample_rules, sold=False,
        )
        MarketListing.objects.create(
            id='ml-active-eq', owner_id='concl-owner', seller_id=self.peer.pk, seller_name=self.peer.name,
            item={
                'quantity': 1,
                'equipment_snapshot': eq_active.snapshot,
                'source': {'kind': 'combat_equipment', 'equipment_id': eq_active.pk},
            },
            initial_quantity=1, remaining_quantity=1, unit_price=Decimal('10'), status='active',
        )
        nb_keep = MarketNoBuy.objects.create(
            id='nb-active-eq', owner_id='concl-owner', actor_id=self.agent.pk, equipment_id=eq_active.pk,
        )
        MarketNoBuy.objects.filter(pk=nb_keep.pk).update(decided_at=self.old_at)
        nb_drop = MarketNoBuy.objects.create(
            id='nb-unlisted-old', owner_id='concl-owner', actor_id=self.agent.pk, equipment_id=eq_unlisted.pk,
        )
        MarketNoBuy.objects.filter(pk=nb_drop.pk).update(decided_at=self.old_at)
        refresh_market_checkpoints()

        loc = cleanup_local_tables(retention_days=3, now=self.now)
        self.assertEqual(loc['orphan_no_buy_deleted'], 1)
        self.assertTrue(MarketNoBuy.objects.filter(pk=nb_keep.pk).exists())
        self.assertFalse(MarketNoBuy.objects.filter(pk=nb_drop.pk).exists())
        reconcile_market()

        # Retained terminal LifeItem (pinned by LifeInterleavingState) keeps item but drops aged LifeRevisions.
        from ..life_models import LifeInterleavingState
        li_retained = LifeItem.objects.create(
            id='li-retained-res', owner_id='concl-owner', actor_id=self.agent.pk, activity='cooking',
            original_at=self.old_at, scheduled_at=self.old_at, status='completed',
            context={'interleaving': {
                'version': 1, 'opportunity_id': 'li-retained-res',
                'expires_at': self.now.isoformat(), 'choices': [],
            }},
        )
        LifeInterleavingState.objects.create(id=self.agent.pk, owner_id='concl-owner', item=li_retained)
        LifeRevision.objects.create(id='lr-aged-retained', item=li_retained, reason='adjust', created_at=self.old_at)
        LifeRevision.objects.create(id='lr-recent-retained', item=li_retained, reason='recent', created_at=self.recent_at)
        checkpoint_life()

        lres = archive_life_details(owner='concl-owner', retention_days=3, now=self.now)
        self.assertEqual(lres['life_items_deleted'], 0)
        self.assertEqual(lres['life_revisions_deleted'], 1)
        self.assertTrue(LifeItem.objects.filter(pk=li_retained.pk).exists())
        self.assertFalse(LifeRevision.objects.filter(pk='lr-aged-retained').exists())
        self.assertTrue(LifeRevision.objects.filter(pk='lr-recent-retained').exists())
        reconcile_life()

    def test_aged_reprice_trimming_and_world_action_null_subquery_fix(self):
        from system_settings.models import WorldAction
        from ..fishing.models import FishingTrip

        MarketConfig.objects.create(id='concl-owner', slot_count=8, seed='reprice-seed')

        sess_list = MarketSession.objects.create(
            id='ms-list-keep', owner_id='concl-owner', actor_id=self.agent.pk,
            status='closed', created_at=self.old_at, expires_at=self.old_at, ended_at=self.old_at,
        )
        sess_reprice_old = MarketSession.objects.create(
            id='ms-reprice-old', owner_id='concl-owner', actor_id=self.agent.pk,
            status='closed', created_at=self.old_at, expires_at=self.old_at, ended_at=self.old_at,
        )
        sess_reprice_new = MarketSession.objects.create(
            id='ms-reprice-new', owner_id='concl-owner', actor_id=self.agent.pk,
            status='closed', created_at=self.recent_at, expires_at=self.recent_at, ended_at=self.recent_at,
        )
        MarketSession.objects.filter(pk__in=[sess_list.pk, sess_reprice_old.pk]).update(created_at=self.old_at)
        MarketSession.objects.filter(pk=sess_reprice_new.pk).update(created_at=self.recent_at)

        tx_list = MarketTransaction.objects.create(
            id='tx-list-keep', owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            session=sess_list, operation={'kind': 'list', 'sku': 'crop.wheat'},
            result={'listing_id': 'ml-reprice-active', 'quantity': 1}, created_at=self.old_at,
        )
        tx_reprice_old = MarketTransaction.objects.create(
            id='tx-reprice-old', owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            session=sess_reprice_old, operation={'kind': 'reprice', 'listing_id': 'ml-reprice-active', 'unit_price': '9'},
            result={'listing_id': 'ml-reprice-active'}, created_at=self.old_at,
        )
        tx_reprice_new = MarketTransaction.objects.create(
            id='tx-reprice-new', owner_id='concl-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            session=sess_reprice_new, operation={'kind': 'reprice', 'listing_id': 'ml-reprice-active', 'unit_price': '8'},
            result={'listing_id': 'ml-reprice-active'}, created_at=self.recent_at,
        )
        MarketTransaction.objects.filter(pk__in=[tx_list.pk, tx_reprice_old.pk]).update(created_at=self.old_at)
        MarketTransaction.objects.filter(pk=tx_reprice_new.pk).update(created_at=self.recent_at)

        listing = MarketListing.objects.create(
            id='ml-reprice-active', owner_id='concl-owner', seller_id=self.agent.pk, seller_name=self.agent.name,
            item={'quantity': 1, 'name': '小麦', 'source': {'sku': 'crop.wheat'}},
            initial_quantity=1, remaining_quantity=1, unit_price=Decimal('8'), status='active',
            operation_keys=[tx_list.pk, tx_reprice_old.pk, tx_reprice_new.pk],
        )
        ordinary = MarketTransaction.objects.create(
            id='tx-ordinary-old', owner_id='concl-owner', actor_id=self.agent.pk,
            actor_name=self.agent.name, session=sess_list, operation={'kind': 'buy_shop'}, result={},
        )
        MarketTransaction.objects.filter(pk=ordinary.pk).update(created_at=self.old_at)
        refresh_market_checkpoints()

        args = {'owner': 'concl-owner', 'retention_days': 3, 'max_rows': 1, 'now': self.now}
        self.assertEqual(archive_market_details(**args, dry_run=True)['transactions_deleted'], 1)
        mres = archive_market_details(**args)
        self.assertEqual(mres['transactions_deleted'], 1)
        self.assertEqual(mres['sessions_deleted'], 1)
        self.assertFalse(MarketTransaction.objects.filter(pk=tx_reprice_old.pk).exists())
        self.assertFalse(MarketSession.objects.filter(pk=sess_reprice_old.pk).exists())
        self.assertTrue(MarketTransaction.objects.filter(pk=tx_list.pk).exists())
        self.assertTrue(MarketTransaction.objects.filter(pk=tx_reprice_new.pk).exists())
        self.assertTrue(MarketTransaction.objects.filter(pk=ordinary.pk).exists())
        listing.refresh_from_db()
        self.assertEqual(listing.operation_keys, [tx_list.pk, tx_reprice_new.pk])
        reconcile_market()

        # Non-empty FishingTrip & MarketSession must NOT block pruning non-fishing or retired-session WorldActions.
        FishingTrip.objects.create(
            id='ft-live-check', life_item_id='li-ft-live', owner_id='concl-owner',
            actor_id=self.agent.pk, actor_name=self.agent.name, status='completed',
        )
        wa_plain = WorldAction.objects.create(
            id='wa-plain-old', actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={'owner_id': 'concl-owner'}, result={},
        )
        wa_retired_sess = WorldAction.objects.create(
            id='wa-retired-ms', actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={'owner_id': 'concl-owner', 'market_energy': True}, result={'session_id': sess_reprice_old.pk},
        )
        wa_live_sess = WorldAction.objects.create(
            id='wa-live-ms', actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={'owner_id': 'concl-owner', 'market_energy': True}, result={'session_id': sess_list.pk},
        )
        wa_live_fish = WorldAction.objects.create(
            id='wa-live-ft', actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={'owner_id': 'concl-owner'}, result={'fishing_trip_id': 'ft-live-check'},
        )
        WorldAction.objects.filter(pk__in=[wa_plain.pk, wa_retired_sess.pk, wa_live_sess.pk, wa_live_fish.pk]).update(
            created_at=self.old_at,
        )

        wres = archive_world_actions(owner='concl-owner', retention_days=2, now=self.now)
        self.assertEqual(wres['world_actions_deleted'], 2)
        self.assertFalse(WorldAction.objects.filter(pk=wa_plain.pk).exists())
        self.assertFalse(WorldAction.objects.filter(pk=wa_retired_sess.pk).exists())
        self.assertTrue(WorldAction.objects.filter(pk=wa_live_sess.pk).exists())
        self.assertTrue(WorldAction.objects.filter(pk=wa_live_fish.pk).exists())

    def test_archival_preserves_source_titles_for_published_post_without_image(self):
        article = Article.objects.create(
            title='无配图的报道', content='正文', author='concl-owner', agent_post_creator_id=self.agent.pk,
        )
        url = 'https://example.com/report'
        action = WorldAction.objects.create(
            id='wa-sourced-post', actor_id=self.agent.pk, status='success', effects_done=True,
            snapshot={'config': {'owner_id': article.author}, 'draft': {'source_urls': [url]},
                      'materials': [{'url': url, 'title': '报道来源'}]},
            result={'post_id': article.pk},
        )
        WorldAction.objects.filter(pk=action.pk).update(created_at=self.old_at)

        self.assertEqual(archive_world_actions(retention_days=2, now=self.now)['world_actions_deleted'], 0)
        self.assertEqual(post_sources(article), [{'url': url, 'title': '报道来源'}])

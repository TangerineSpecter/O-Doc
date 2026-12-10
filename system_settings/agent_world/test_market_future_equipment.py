"""Future-level equipment must survive every automatic market route."""
import json
from decimal import Decimal
from unittest.mock import patch

from django.apps import apps
from django.core import serializers
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from system_settings.models import WorldAction
from . import test_market_automation as fixtures
from .combat.archive import append_checkpoint
from .combat.equipment_market import pending_preparation_actions, preparation_statuses
from .combat.equipment_protection import above_resident_level, protected_equipment_ids
from .combat.explorations import request
from .combat.facts import append
from .combat.models import CombatFact, EquipmentInstance
from .combat.preparation import context
from .combat.preparation_decision import _process_equipment, _record_gear_decision
from .combat.profiles import ensure
from .combat.queries import market_context
from .combat.store import current
from .market_decision_candidates import candidates
from .market_equipment_candidates import equipment_candidates
from .market_models import MarketListing, MarketTransaction
from .market_service import trade
from .market_sessions import close_session, enter
from .life_config import DEFAULTS
from .life_models import LifeConfig


class FutureEquipmentMarketTests(TestCase):
    plan = fixtures.MarketAutomationTests.plan
    tick = fixtures.MarketAutomationTests.tick
    def setUp(self):
        fixtures.MarketAutomationTests.setUp(self)
        self.profile = ensure('admin', self.a)
        self.buyer = ensure('admin', self.b)
        self.catalog = current(self.profile.catalog_id)
        self.starter = EquipmentInstance.objects.get(pk=self.profile.loadout['weapon'])
        LifeConfig.objects.update_or_create(pk='admin', defaults={'migrated': True,
            'settings': {**DEFAULTS, 'market_automation_v2': True, 'agent_ids': [self.a.pk, self.b.pk]}})

    def gear(self, identity, level=2):
        return EquipmentInstance.objects.create(pk=identity, owner_id='admin', actor_id=self.a.pk,
            catalog_id=self.profile.catalog_id, template_id=self.starter.template_id,
            snapshot={**self.starter.snapshot, 'level': level}, rules=self.starter.rules, value=40)

    def intent(self, gear, action):
        return append(self.profile, f'intent:{gear.pk}:{action}', 'gear_prepare',
            {'equipment_id': gear.pk, 'action': action, 'decision_source': 'decision_model'})

    def set_level(self, profile, level):
        profile.progression = {**profile.progression, 'level': level}
        profile.save(update_fields=['progression'])
        append_checkpoint(profile, force=True)

    def test_future_guard_uses_strict_level_and_fails_closed(self):
        self.assertTrue(above_resident_level({'level': 46}, {'level': 45}))
        self.assertFalse(above_resident_level({'level': 46}, {'level': 46}))
        self.assertTrue(above_resident_level({}, {'level': 45}))

    def test_future_gear_is_not_a_market_candidate_or_valid_transaction(self):
        future = self.gear('future')
        normal = self.gear('normal', level=1)
        marked = self.gear('marked-future')
        self.intent(marked, 'sell')
        offered = {row['id'] for row in market_context('admin', self.a)['equipment']}
        self.assertIn(normal.pk, offered)
        self.assertNotIn(future.pk, offered)
        self.assertNotIn(marked.pk, offered)
        self.assertNotIn(future.pk, {row['arguments'].get('equipment_id') for row in candidates('admin', self.a)})
        self.assertEqual(pending_preparation_actions('admin', self.a.pk), [])
        session = enter('admin', self.a, 'future-seller', task=self.task, mode='batch', now=self.now)
        before = self.a.money
        with self.assertRaisesMessage(ValueError, '装备等级高于角色等级'):
            trade(session, self.a, 'reject-future-sale', {'kind': 'sell_combat_equipment',
                'equipment_id': future.pk}, self.now)
        with self.assertRaisesMessage(ValueError, '装备等级高于角色等级'):
            trade(session, self.a, 'reject-automatic-override', {'kind': 'sell_combat_equipment',
                'equipment_id': future.pk}, self.now, owner_manual=True)
        with self.assertRaisesMessage(ValueError, '装备等级高于角色等级'):
            trade(session, self.a, 'reject-future-list', {'kind': 'list_combat_equipment',
                'equipment_id': future.pk, 'unit_price': '10'}, self.now)
        future.refresh_from_db()
        self.a.refresh_from_db()
        self.assertFalse(future.sold)
        self.assertEqual(self.a.money, before)
        self.assertFalse(MarketTransaction.objects.exists())
        self.assertFalse(MarketListing.objects.exists())
        close_session(session, 'done', self.now)

    def test_owner_can_explicitly_sell_a_future_item(self):
        from rest_framework.test import APIClient
        future = self.gear('manual-future')
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.post(f'/api/settings/agent-world/combat/agents/{self.a.pk}/',
            {'key': 'manual-sale', 'operation': 'trade', 'sessionKey': 'manual-future-sale',
             'trade': {'kind': 'sell_combat_equipment', 'equipmentId': future.pk}}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        future.refresh_from_db()
        self.assertTrue(future.sold)

    def test_mcp_tool_cannot_bypass_future_protection(self):
        from .market_tools import call_market_tool
        future = self.gear('mcp-future')
        session = enter('admin', self.a, 'mcp-future-sale', now=self.now)
        with self.assertRaisesMessage(ValueError, '装备等级高于角色等级'):
            call_market_tool('sell_combat_equipment', {'request_id': 'mcp-sale',
                'session_id': session.pk, 'equipment_id': future.pk}, self.a)
        future.refresh_from_db()
        self.assertFalse(future.sold)
        self.assertFalse(MarketTransaction.objects.exists())

    def test_only_future_intents_do_not_trigger_market_entry_or_spend_energy(self):
        future = self.gear('future-only')
        self.intent(future, 'list')
        plan = self.plan()
        tick = self.tick(plan)
        tick.scheduled_at = self.now
        tick.save(update_fields=['scheduled_at'])
        with patch('system_settings.agent_world.market_tick.ensure_ticks', return_value=0), \
             patch('system_settings.agent_world.market_planning.refresh_queue_needs', return_value=0), \
             patch('system_settings.agent_world.market_bait_refresh.refresh_bait_needs', return_value=0):
            from .market_tick import run
            result = run(self.now)
        self.assertEqual(result['entered'], 0)
        self.assertFalse(WorldAction.objects.filter(snapshot__market_energy=True).exists())
        self.assertFalse(MarketListing.objects.exists())

    def test_text_preparation_cannot_create_new_high_level_sale_intent(self):
        future = self.gear('text-future')
        run = request('admin', self.a, 'future-preparation', {})
        self.assertNotIn(future.pk, {row['id'] for row in context(run)['adventure']['equipment']})
        self.assertFalse(_record_gear_decision(run, future, 'sell', 'decision_model'))
        self.assertFalse(_record_gear_decision(run, future, 'list', 'decision_model'))

    def test_old_under_level_intent_never_fires_after_level_up(self):
        future = self.gear('old-sale')
        self.intent(future, 'sell')
        self.set_level(self.profile, 2)
        intents, review = preparation_statuses([self.a.pk], 'admin')[self.a.pk]
        self.assertNotIn(future.pk, intents)
        self.assertIn(future.pk, review)
        self.assertEqual(pending_preparation_actions('admin', self.a.pk), [])
        self.assertNotIn(future.pk, {row['id'] for row in market_context('admin', self.a)['equipment']})
        session = enter('admin', self.a, 'old-intent-seller', task=self.task, mode='batch', now=self.now)
        with self.assertRaisesMessage(ValueError, '旧出售决定需要'):
            trade(session, self.a, 'old-intent-sale', {'kind': 'sell_combat_equipment',
                'equipment_id': future.pk}, self.now)
        close_session(session, 'done', self.now)

        run = request('admin', self.a, 'reconsider-after-level', {})
        self.assertIn(future.pk, {row['id'] for row in context(run)['adventure']['equipment']})
        with patch('system_settings.agent_world.combat.preparation_decision._choice',
                   return_value=('replace', {'choice': 'replace', 'source': 'decision_model'})):
            _process_equipment(run, self.a, self.profile, self.catalog, {}, lambda: None, {})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.loadout['weapon'], future.pk)
        self.assertNotIn(future.pk, preparation_statuses([self.a.pk], 'admin')[self.a.pk][1])
        future.refresh_from_db()
        self.assertFalse(future.sold)

    def test_new_valid_decision_supersedes_under_level_intent(self):
        future = self.gear('rejudged-sale')
        self.intent(future, 'sell')
        self.set_level(self.profile, 2)
        run = request('admin', self.a, 'rejudge-sale', {})
        self.assertTrue(_record_gear_decision(run, future, 'sell', 'decision_model'))
        intents, review = preparation_statuses([self.a.pk], 'admin')[self.a.pk]
        self.assertIn(future.pk, intents)
        self.assertNotIn(future.pk, review)
        self.assertEqual([row['equipment_id'] for row in pending_preparation_actions('admin', self.a.pk)], [future.pk])

    def test_old_future_listing_cannot_be_bought_before_review(self):
        future = self.gear('old-listing')
        self.intent(future, 'list')
        listing = MarketListing.objects.create(pk='old-future-listing', owner_id='admin',
            seller_id=self.a.pk, seller_name=self.a.name, initial_quantity=1, remaining_quantity=1,
            unit_price=Decimal('10'), item={'name': future.snapshot['name'], 'quantity': 1,
                'value': str(future.value), 'source': {'kind': 'combat_equipment', 'equipment_id': future.pk},
                'equipment_snapshot': future.snapshot})
        self.set_level(self.buyer, 2)
        self.assertIn(future.pk, protected_equipment_ids('admin', [future]))
        self.assertNotIn(listing.pk, {row['listing_id'] for row in equipment_candidates('admin', self.b.pk)})
        self.assertNotIn(listing.pk, {row['arguments'].get('listing_id') for row in candidates('admin', self.b)})
        session = enter('admin', self.b, 'future-buyer', now=self.now)
        before = self.b.money
        with self.assertRaisesMessage(ValueError, '装备等级高于卖家等级'):
            trade(session, self.b, 'reject-future-purchase', {'kind': 'buy_listing',
                'listing_id': listing.pk, 'version': 1, 'quantity': 1}, self.now)
        self.set_level(self.profile, 2)
        self.assertNotIn(listing.pk, {row['listing_id'] for row in equipment_candidates('admin', self.b.pk)})
        self.assertNotIn(listing.pk, {row['arguments'].get('listing_id') for row in candidates('admin', self.b)})
        with self.assertRaisesMessage(ValueError, '旧上架决定需要重新判断'):
            trade(session, self.b, 'reject-old-purchase', {'kind': 'buy_listing',
                'listing_id': listing.pk, 'version': 1, 'quantity': 1}, self.now)
        self.b.refresh_from_db()
        listing.refresh_from_db()
        future.refresh_from_db()
        self.assertEqual(self.b.money, before)
        self.assertEqual(listing.status, 'active')
        self.assertEqual(future.actor_id, self.a.pk)
        self.assertFalse(MarketTransaction.objects.exists())

    def test_listing_without_surviving_intent_is_conservatively_blocked(self):
        gear = self.gear('missing-intent', level=1)
        listing = MarketListing.objects.create(pk='missing-intent-listing', owner_id='admin',
            seller_id=self.a.pk, seller_name=self.a.name, initial_quantity=1, remaining_quantity=1,
            unit_price=Decimal('10'), item={'name': gear.snapshot['name'], 'quantity': 1,
                'value': str(gear.value), 'source': {'kind': 'combat_equipment', 'equipment_id': gear.pk},
                'equipment_snapshot': gear.snapshot})
        self.assertIn(gear.pk, protected_equipment_ids('admin', [gear], require_listing_intent=True))
        session = enter('admin', self.b, 'unknown-listing-buyer', now=self.now)
        with self.assertRaisesMessage(ValueError, '旧上架决定需要重新判断'):
            trade(session, self.b, 'unknown-listing-purchase', {'kind': 'buy_listing',
                'listing_id': listing.pk, 'version': 1, 'quantity': 1}, self.now)

    def test_intent_with_missing_growth_history_requires_review(self):
        gear = self.gear('missing-growth', level=1)
        self.intent(gear, 'sell')
        CombatFact.objects.filter(actor_id=self.a.pk).exclude(kind='gear_prepare').delete()
        intents, review = preparation_statuses([self.a.pk], 'admin')[self.a.pk]
        self.assertNotIn(gear.pk, intents)
        self.assertIn(gear.pk, review)

    def test_many_intents_are_checked_in_a_bounded_number_of_queries(self):
        gear = self.gear('batch-0')
        self.intent(gear, 'sell')
        with CaptureQueriesContext(connection) as one:
            preparation_statuses([self.a.pk], 'admin')
        for index in range(1, 9):
            gear = self.gear(f'batch-{index}')
            self.intent(gear, 'sell')
        with CaptureQueriesContext(connection) as many:
            statuses = preparation_statuses([self.a.pk], 'admin')
        self.assertEqual(len(statuses[self.a.pk][1]), 9)
        self.assertLessEqual(len(many), len(one) + 1)

    def test_batch_reviews_each_resident_against_their_own_history(self):
        first = self.gear('actor-a-future')
        self.intent(first, 'sell')
        second = EquipmentInstance.objects.create(pk='actor-b-future', owner_id='admin', actor_id=self.b.pk,
            catalog_id=self.buyer.catalog_id, template_id=self.starter.template_id,
            snapshot={**self.starter.snapshot, 'level': 2}, rules=self.starter.rules, value=40)
        self.set_level(self.buyer, 2)
        append(self.buyer, 'actor-b-valid-sale', 'gear_prepare',
               {'equipment_id': second.pk, 'action': 'sell', 'decision_source': 'decision_model'})
        statuses = preparation_statuses([self.a.pk, self.b.pk], 'admin')
        self.assertIn(first.pk, statuses[self.a.pk][1])
        self.assertIn(second.pk, statuses[self.b.pk][0])
        self.assertNotIn(second.pk, statuses[self.b.pk][1])

    def test_review_requirement_survives_existing_sync_snapshot(self):
        from .combat.sync import validate_source
        future = self.gear('sync-future')
        append_checkpoint(self.profile, force=True)
        self.intent(future, 'sell')
        self.set_level(self.profile, 2)
        exported = serializers.serialize('json', [row
            for model in apps.get_app_config('system_settings').get_models()
            if model.__name__ != 'CombatRuntime' for row in model.objects.all()])
        validate_source(json.loads(exported))
        for restored in serializers.deserialize('json', exported):
            restored.save()
        intents, review = preparation_statuses([self.a.pk], 'admin')[self.a.pk]
        self.assertNotIn(future.pk, intents)
        self.assertIn(future.pk, review)

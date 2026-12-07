"""Tests for deep battle-count-based combat archiving, party atomicity, and strict sync invariants."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from django.test import TransactionTestCase
from django.utils import timezone

from system_settings.models import Agent, SyncEntityState
from system_settings.sync_state import canonical_hash
from user.models import UserProfile
from utils.sync_policy import SyncError
from ..analytics.archive import identity as analytics_identity
from ..analytics.models import ARCHIVE_VERSION, ResidentAnalyticsDay, ResidentAnalyticsWork
from ..life_time import SHANGHAI, local_time, storage_time
from ..market_models import MarketListing, MarketSession, MarketTransaction
from ..models import WorldLedger
from .analytics_models import CombatPartyCoverage, CombatPartyDay, CombatPartySettlement
from .archive import append_checkpoint
from .deep_archive import archive_combat_history
from .facts import append as append_fact, frame_digest
from .history_snapshot import verify_chain
from .models import (
    CombatEncounter,
    CombatFact,
    CombatIntegrity,
    CombatProfile,
    CombatRuntime,
    EquipmentInstance,
    Exploration,
)
from .party_models import AdventureEvent, AdventureMember, AdventureParty, AdventureWave
from .profiles import ensure as ensure_profile
from .queries import profile_view
from .summary_verification import verify_actors


class CombatDeepArchiveTests(TransactionTestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username='combat_arc_user', password='pw')
        UserProfile.objects.update_or_create(user=self.user, defaults={'userid': 'combat-owner'})
        self.agent = Agent.objects.create(id='combat-arc-actor', name='冒险者')
        with transaction.atomic():
            self.profile = ensure_profile('combat-owner', self.agent)
        self.now = local_time()
        init_at = storage_time(datetime.combine(self.now.date() - timedelta(days=20), time(9, 0), SHANGHAI))
        CombatFact.objects.filter(actor_id=self.agent.pk).update(created_at=init_at)

    def _seal_day(self, day):
        pk = analytics_identity('combat-owner', day)
        contribution = {
            'residents': {}, 'events': [], 'keyed': [], 'articles': {'authors': {}, 'senders': {}, 'rows': []},
            'ledger': [], 'outcomes': {}, 'destinations': {}, 'wins': {}, 'notes': [],
            'fishing': [], 'lottery': {}, 'combat': {},
        }
        dig = canonical_hash([ARCHIVE_VERSION, 'combat-owner', day.isoformat(), contribution])
        ResidentAnalyticsDay.objects.update_or_create(
            pk=pk, defaults={
                'owner_id': 'combat-owner', 'day': day, 'version': ARCHIVE_VERSION,
                'contribution': contribution, 'digest': dig, 'sealed': True, 'sealed_at': timezone.now(),
            },
        )
        ResidentAnalyticsWork.objects.update_or_create(
            pk=pk, defaults={
                'owner_id': 'combat-owner', 'day': day, 'verified_digest': dig, 'dirty': False, 'sealed': True,
            },
        )

    def _create_completed_run(self, index: int, days_ago: int, monster_id: str, killed: bool = True):
        day = self.now.date() - timedelta(days=days_ago)
        at = storage_time(datetime.combine(day, time(10, 0), SHANGHAI))
        run_id = f'run-{index}'
        party_id = f'party-{index}'
        party = AdventureParty.objects.create(
            id=party_id, owner_id='combat-owner', catalog_id=self.profile.catalog_id,
            dungeon_id='dungeon.meadow', leader_id=self.agent.pk, status='completed',
            head=1, ends_at=at + timedelta(minutes=30), created_at=at,
        )
        run = Exploration.objects.create(
            id=run_id, owner_id='combat-owner', actor_id=self.agent.pk, actor_name=self.agent.name,
            catalog_id=self.profile.catalog_id, status='completed', phase='completed',
            snapshot={'party_id': party_id, 'plan': {'dungeon_id': 'dungeon.meadow'}},
            result={'kills': 1 if killed else 0, 'experience': 20, 'rewards': []},
            created_at=at, ended_at=at + timedelta(minutes=30),
        )
        AdventureMember.objects.create(
            id=f'member-{index}', party_id=party_id, exploration_id=run_id,
            owner_id='combat-owner', actor_id=self.agent.pk, active=False,
            joined_at=at, ends_at=at + timedelta(minutes=30), left_at=at + timedelta(minutes=30),
        )
        AdventureWave.objects.create(
            id=f'{party_id}:1', party_id=party_id, owner_id='combat-owner', number=1,
            snapshot={'monsters': []}, result={'kills': []}, created_at=at, ended_at=at + timedelta(minutes=5),
        )
        AdventureEvent.objects.create(
            id=f'ev-{index}', party_id=party_id, owner_id='combat-owner', sequence=1,
            kind='wave', payload={}, digest='d' * 64, created_at=at,
        )
        CombatPartyCoverage.objects.create(id=party_id, owner_id='combat-owner', source={}, days=[day.isoformat()])
        CombatPartyDay.objects.create(
            id=f'pday-{index}', party_id=party_id, owner_id='combat-owner', day=day,
            first_sequence=1, last_sequence=1, groups=[],
        )
        CombatPartySettlement.objects.create(
            id=party_id, owner_id='combat-owner',
            content={'party_id': party_id, 'owner_id': 'combat-owner', 'runs': [], 'kills': []},
            digest='e' * 64,
        )
        CombatRuntime.objects.create(id=run_id, owner_id='combat-owner', authorized=False)
        CombatRuntime.objects.create(id=party_id, owner_id='combat-owner', authorized=False)
        CombatEncounter.objects.create(
            id=f'{run_id}:1', exploration_id=run_id, owner_id='combat-owner', actor_id=self.agent.pk,
            number=1, monster={'id': monster_id, 'name': monster_id, 'rank': 'normal', 'level': 1},
            result={'killed': killed}, started_at=at, ended_at=at + timedelta(minutes=5),
        )
        with transaction.atomic():
            f1 = append_fact(self.profile, f'depart-{index}', 'depart', {'plan': {'dungeon_id': 'dungeon.meadow'}}, run)
            f2 = append_fact(self.profile, f'pause-{index}', 'pause', {}, run)
            f3 = append_fact(self.profile, f'resume-{index}', 'resume', {}, run)
        CombatFact.objects.filter(pk__in=[f1.pk, f2.pk, f3.pk]).update(created_at=at)
        return run, day

    def test_deep_archive_keeps_latest_three_and_preserves_discoveries_and_checkpoint_chain(self):
        # Ensure starter equipment has frozen rules so append_checkpoint succeeds cleanly.
        sample_rules = {'slot': 'weapon', 'grip': 'one_handed', 'jobs': ['adventurer'], 'required_level': 1}
        EquipmentInstance.objects.filter(actor_id=self.agent.pk).update(rules=sample_rules)

        days = []
        for idx in range(1, 4):
            _, day = self._create_completed_run(idx, days_ago=15 - idx, monster_id=f'monster.m{idx}', killed=(idx % 2 == 1))
            days.append(day)

        old_at = storage_time(datetime.combine(days[0], time(12, 0), SHANGHAI))
        sold_eq = EquipmentInstance.objects.create(
            id='eq-sold-old', owner_id='combat-owner', actor_id=self.agent.pk,
            catalog_id=self.profile.catalog_id, template_id='equip.sword',
            snapshot={'name': '旧长剑', 'slot': 'weapon'}, rules=sample_rules, value=Decimal('12'), sold=True,
        )
        EquipmentInstance.objects.filter(pk=sold_eq.pk).update(created_at=old_at, updated_at=old_at)
        owned_eq = EquipmentInstance.objects.create(
            id='eq-owned', owner_id='combat-owner', actor_id=self.agent.pk,
            catalog_id=self.profile.catalog_id, template_id='equip.axe',
            snapshot={'name': '战斧', 'slot': 'weapon'}, rules=sample_rules, value=Decimal('20'), sold=False,
        )
        CombatIntegrity.objects.filter(pk=self.agent.pk).update(frame=frame_digest(self.agent.pk))

        # Daily checkpoint created between older runs (1..3) and latest 3 runs (4..6), matching production.
        with transaction.atomic():
            cp = append_checkpoint(self.profile)
        self.assertIsNotNone(cp)
        cp_at = storage_time(datetime.combine(days[-1] + timedelta(days=1), time(0, 5), SHANGHAI))
        CombatFact.objects.filter(pk=cp.pk).update(created_at=cp_at)

        for idx in range(4, 7):
            _, day = self._create_completed_run(idx, days_ago=10 - idx, monster_id=f'monster.m{idx}', killed=(idx % 2 == 1))
            days.append(day)

        before_profile = profile_view('combat-owner', self.agent)

        # Even before daily sealing, combat archiving is decoupled and immediately eligible to retire runs 1..3.
        preview = archive_combat_history(owner='combat-owner', keep_battles=3, seal_cutoff_days=2,
                                         now=self.now, dry_run=True)
        self.assertEqual(preview['runs_retired'], 3)
        self.assertEqual(preview['unsealed_skipped'], 0)

        for day in days:
            self._seal_day(day)

        # Backfill protection cleanly blocks writes.
        with patch('system_settings.agent_world.combat.deep_archive.is_protected', return_value=True):
            protected = archive_combat_history(owner='combat-owner', keep_battles=3, seal_cutoff_days=2, now=self.now)
        self.assertTrue(protected.get('archive_blocked'))
        self.assertEqual(Exploration.objects.count(), 6)

        # A single checkpoint spans all three older parties. A one-party batch
        # must wait because the other two parties still need their sources.
        limited = archive_combat_history(owner='combat-owner', keep_battles=3, max_parties=1,
                                         seal_cutoff_days=2, now=self.now, dry_run=True)
        self.assertEqual((limited['runs_retired'], limited['parties_deleted']), (0, 0))
        first_departure = CombatFact.objects.get(pk='depart-1')
        self.assertLessEqual(limited['facts_deleted'], CombatFact.objects.filter(
            actor_id=self.agent.pk, sequence__lt=first_departure.sequence,
        ).count())

        validator = 'system_settings.agent_world.combat.deep_archive._validate_archive_snapshot'
        with patch(validator, side_effect=SyncError('恢复校验失败')):
            rejected = archive_combat_history(owner='combat-owner', keep_battles=3, now=self.now)
        self.assertTrue(rejected['archive_blocked'])
        self.assertEqual(Exploration.objects.count(), 6)
        self.assertTrue(CombatFact.objects.filter(pk='depart-1').exists())
        self.assertEqual(CombatIntegrity.objects.get(pk=self.agent.pk).archive_sequence, 0)

        # Run real fast per-actor chain & frame verification without mocking validator!
        res = archive_combat_history(owner='combat-owner', keep_battles=3, seal_cutoff_days=2, now=self.now)
        self.assertNotIn('archive_blocked', res)
        self.assertEqual(res['runs_retired'], 3)
        self.assertEqual(res['parties_deleted'], 3)
        self.assertEqual(res['encounters_deleted'], 3)
        self.assertEqual(res['sold_equipment_deleted'], 1)
        self.assertGreater(res['facts_deleted'], 0)

        self.assertEqual(set(Exploration.objects.values_list('id', flat=True)), {'run-4', 'run-5', 'run-6'})
        self.assertEqual(set(AdventureParty.objects.values_list('id', flat=True)), {'party-4', 'party-5', 'party-6'})
        self.assertTrue(EquipmentInstance.objects.filter(pk=owned_eq.pk).exists())
        self.assertFalse(EquipmentInstance.objects.filter(pk=sold_eq.pk).exists())
        self.assertFalse(SyncEntityState.objects.filter(object_pk='run-1').exists())

        # Verify strict checkpoint-anchored chain continuity (`verify_chain`) and tail checkpoint equipment parity.
        chain = CombatIntegrity.objects.get(pk=self.agent.pk)
        ordered = list(CombatFact.objects.filter(actor_id=self.agent.pk).order_by('sequence').values(
            'id', 'actor_id', 'owner_id', 'sequence', 'kind', 'exploration_id',
            'elapsed_seconds', 'payload', 'previous_hash', 'digest',
        ))
        self.assertEqual(ordered[0]['kind'], 'checkpoint')
        self.assertEqual(ordered[0]['sequence'], chain.archive_sequence + 1)
        verify_chain(
            ordered,
            {
                'head': chain.head, 'digest': chain.digest, 'owner_id': chain.owner_id,
                'archive_sequence': chain.archive_sequence, 'archive_digest': chain.archive_digest,
            },
            self.agent.pk,
            'combat-owner',
        )
        # Tail checkpoint appended after sold equipment deletion matches exact surviving equipment set.
        self.assertEqual(ordered[-1]['kind'], 'checkpoint')
        self.assertEqual(
            set(ordered[-1]['payload']['equipment'].keys()),
            set(EquipmentInstance.objects.filter(actor_id=self.agent.pk).values_list('id', flat=True)),
        )
        self.assertEqual(chain.frame, frame_digest(self.agent.pk))

        # Discoveries remain 100% lossless after deleting old encounters, facts, and sold equipment.
        after_profile = profile_view('combat-owner', self.agent)
        self.assertEqual(after_profile['discoveries'], before_profile['discoveries'])

        # Post-archive live writes and summary_verification still pass.
        with transaction.atomic():
            append_fact(self.profile, 'post-archive-equip', 'equip', {'slot': 'weapon'})
            verified = verify_actors('combat-owner', {self.agent.pk}, 10000, set())
        self.assertIn(('combat-owner', self.agent.pk), verified)

    def test_sold_listing_retires_only_when_both_transfer_facts_and_ledger_can_retire(self):
        buyer = Agent.objects.create(id='combat-arc-buyer', name='买方')
        _, old_day = self._create_completed_run(1, 15, 'monster.old')
        at = storage_time(datetime.combine(old_day, time(12), SHANGHAI))
        listing = MarketListing.objects.create(
            pk='sold-gear', owner_id='combat-owner', seller_id=self.agent.pk, seller_name=self.agent.name,
            item={'source': {'kind': 'combat_equipment'}}, status='sold',
            initial_quantity=1, remaining_quantity=0, unit_price=Decimal('1'), created_at=at,
        )
        MarketListing.objects.filter(pk=listing.pk).update(updated_at=at)
        session = MarketSession.objects.create(pk='buyer-session', owner_id='combat-owner', actor_id=buyer.pk,
                                               status='closed', created_at=at, expires_at=at, ended_at=at)
        sale = MarketTransaction.objects.create(pk='buy-gear', owner_id='combat-owner', actor_id=buyer.pk,
                                                session=session, created_at=at,
                                                operation={'kind': 'buy_listing', 'listing_id': listing.pk})
        for actor, amount in ((self.agent, '1.00'), (buyer, '-1.00')):
            WorldLedger.objects.create(pk=f'market:{sale.pk}:{actor.pk}', agent_id=actor.pk,
                                       kind='market', amount=Decimal(amount), created_at=at,
                                       snapshot={'market_transaction_id': sale.pk})
        payload = {'listing_id': listing.pk, 'transaction_id': sale.pk}
        with transaction.atomic():
            buyer_profile = ensure_profile('combat-owner', buyer)
            outgoing = append_fact(self.profile, 'test-gear-out', 'gear_trade_out', payload)
            incoming = append_fact(buyer_profile, 'test-gear-in', 'gear_trade_in', payload)
            checkpoint = append_checkpoint(self.profile)
        CombatFact.objects.filter(pk__in=[outgoing.pk, incoming.pk, checkpoint.pk]).update(created_at=at)
        _, new_day = self._create_completed_run(2, 10, 'monster.new')
        for day in (old_day, new_day):
            self._seal_day(day)

        with patch('system_settings.agent_world.combat.deep_archive._validate_archive_snapshot'):
            result = archive_combat_history(owner='combat-owner', keep_battles=1, now=self.now)
        self.assertEqual(result['runs_retired'], 0)
        self.assertEqual(CombatFact.objects.filter(pk__in=[outgoing.pk, incoming.pk]).count(), 2)
        with transaction.atomic():
            buyer_checkpoint = append_checkpoint(buyer_profile)
        CombatFact.objects.filter(pk=buyer_checkpoint.pk).update(created_at=at)
        balances = list(WorldLedger.objects.order_by().values('agent_id').annotate(total=Sum('amount')).order_by('agent_id'))
        with patch('system_settings.agent_world.combat.deep_archive._validate_archive_snapshot'):
            result = archive_combat_history(owner='combat-owner', keep_battles=1, now=self.now)
        self.assertEqual(result['runs_retired'], 1)
        self.assertEqual(result['market_listings_deleted'], 1)
        self.assertFalse(MarketListing.objects.filter(pk=listing.pk).exists())
        self.assertFalse(MarketTransaction.objects.filter(pk=sale.pk).exists())
        self.assertFalse(CombatFact.objects.filter(pk__in=[outgoing.pk, incoming.pk]).exists())
        self.assertEqual(balances, list(WorldLedger.objects.order_by().values('agent_id')
                                        .annotate(total=Sum('amount')).order_by('agent_id')))

    def test_party_atomicity_protects_shared_party_when_teammate_still_keeps_it(self):
        """A shared AdventureParty cannot be retired if ANY teammate still keeps that run in their latest 3."""
        teammate = Agent.objects.create(id='combat-arc-teammate', name='队友')
        with transaction.atomic():
            tm_profile = ensure_profile('combat-owner', teammate)
        sample_rules = {'slot': 'weapon', 'grip': 'one_handed', 'jobs': ['adventurer'], 'required_level': 1}
        EquipmentInstance.objects.filter(actor_id__in=[self.agent.pk, teammate.pk]).update(rules=sample_rules)
        init_at = storage_time(datetime.combine(self.now.date() - timedelta(days=20), time(9, 0), SHANGHAI))
        CombatFact.objects.filter(actor_id=teammate.pk).update(created_at=init_at)

        days = []
        # Create 2 old shared parties (1, 2) where BOTH actors participated, then checkpoint both actors,
        # then 1 shared party (3) that teammate still keeps (teammate only has 3 total runs) while self.agent has 6 runs.
        for idx in (1, 2):
            run, day = self._create_completed_run(idx, days_ago=15 - idx, monster_id=f'monster.s{idx}')
            days.append(day)
            at = run.created_at
            tm_run = Exploration.objects.create(
                id=f'tm-run-{idx}', owner_id='combat-owner', actor_id=teammate.pk, actor_name=teammate.name,
                catalog_id=tm_profile.catalog_id, status='completed', phase='completed',
                snapshot={'party_id': f'party-{idx}', 'plan': {'dungeon_id': 'dungeon.meadow'}},
                result={'kills': 1, 'experience': 20, 'rewards': []},
                created_at=at, ended_at=at + timedelta(minutes=30),
            )
            AdventureMember.objects.create(
                id=f'tm-member-{idx}', party_id=f'party-{idx}', exploration_id=tm_run.pk,
                owner_id='combat-owner', actor_id=teammate.pk, active=False,
                joined_at=at, ends_at=at + timedelta(minutes=30), left_at=at + timedelta(minutes=30),
            )
            with transaction.atomic():
                f = append_fact(tm_profile, f'tm-depart-{idx}', 'depart', {'plan': {'dungeon_id': 'dungeon.meadow'}}, tm_run)
            CombatFact.objects.filter(pk=f.pk).update(created_at=at)

        with transaction.atomic():
            cp1 = append_checkpoint(self.profile)
            cp2 = append_checkpoint(tm_profile)
        cp_at = storage_time(datetime.combine(days[-1] + timedelta(days=1), time(0, 5), SHANGHAI))
        CombatFact.objects.filter(pk__in=[cp1.pk, cp2.pk]).update(created_at=cp_at)

        # Party 3 is shared: self.agent has runs 4,5,6 after it so self.agent would want to retire party-3,
        # BUT teammate only has runs 1,2,3 (total 3 runs!) so teammate keeps party-3 -> party-3 MUST stay intact for both!
        run3, day3 = self._create_completed_run(3, days_ago=11, monster_id='monster.s3')
        days.append(day3)
        tm_run3 = Exploration.objects.create(
            id='tm-run-3', owner_id='combat-owner', actor_id=teammate.pk, actor_name=teammate.name,
            catalog_id=tm_profile.catalog_id, status='completed', phase='completed',
            snapshot={'party_id': 'party-3', 'plan': {'dungeon_id': 'dungeon.meadow'}},
            result={'kills': 1, 'experience': 20, 'rewards': []},
            created_at=run3.created_at, ended_at=run3.ended_at,
        )
        AdventureMember.objects.create(
            id='tm-member-3', party_id='party-3', exploration_id=tm_run3.pk,
            owner_id='combat-owner', actor_id=teammate.pk, active=False,
            joined_at=run3.created_at, ends_at=run3.ended_at, left_at=run3.ended_at,
        )
        with transaction.atomic():
            f3 = append_fact(tm_profile, 'tm-depart-3', 'depart', {'plan': {'dungeon_id': 'dungeon.meadow'}}, tm_run3)
        CombatFact.objects.filter(pk=f3.pk).update(created_at=run3.created_at)

        # Also give teammate 2 newer runs so party-1 & party-2 are outside teammate's latest 3, while party-3 stays in latest 3.
        for idx in (4, 5):
            run, day = self._create_completed_run(idx, days_ago=10 - idx, monster_id=f'monster.s{idx}')
            days.append(day)
            tm_r = Exploration.objects.create(
                id=f'tm-run-{idx}', owner_id='combat-owner', actor_id=teammate.pk, actor_name=teammate.name,
                catalog_id=tm_profile.catalog_id, status='completed', phase='completed',
                snapshot={'party_id': f'party-{idx}', 'plan': {'dungeon_id': 'dungeon.meadow'}},
                result={'kills': 1, 'experience': 20, 'rewards': []},
                created_at=run.created_at, ended_at=run.ended_at,
            )
            AdventureMember.objects.create(
                id=f'tm-member-{idx}', party_id=f'party-{idx}', exploration_id=tm_r.pk,
                owner_id='combat-owner', actor_id=teammate.pk, active=False,
                joined_at=run.created_at, ends_at=run.ended_at, left_at=run.ended_at,
            )
            with transaction.atomic():
                fi = append_fact(tm_profile, f'tm-depart-{idx}', 'depart', {'plan': {'dungeon_id': 'dungeon.meadow'}}, tm_r)
            CombatFact.objects.filter(pk=fi.pk).update(created_at=run.created_at)

        # Give self.agent a 6th solo/own party so self.agent's latest 3 are 4,5,6 (not 3!).
        _, day6 = self._create_completed_run(6, days_ago=4, monster_id='monster.s6')
        days.append(day6)

        for day in days:
            self._seal_day(day)

        with patch('system_settings.agent_world.combat.deep_archive._validate_archive_snapshot'):
            res = archive_combat_history(owner='combat-owner', keep_battles=3, seal_cutoff_days=2, now=self.now)
        # Parties 1 & 2 retire completely (4 runs total across both actors), while party-3 stays intact for BOTH!
        self.assertEqual(res['parties_deleted'], 2)
        self.assertEqual(res['runs_retired'], 4)
        self.assertTrue(AdventureParty.objects.filter(pk='party-3').exists())
        self.assertTrue(Exploration.objects.filter(pk='run-3').exists())
        self.assertTrue(Exploration.objects.filter(pk='tm-run-3').exists())
        self.assertFalse(AdventureParty.objects.filter(pk='party-1').exists())
        self.assertFalse(Exploration.objects.filter(pk='run-1').exists())
        self.assertFalse(Exploration.objects.filter(pk='tm-run-1').exists())

    def test_unsealed_same_day_combat_archives_immediately_preserving_exact_analytics_until_sealed(self):
        """Retiring unsealed same-day combat folds exact stats into CombatIntegrity.archive_days and prunes on seal."""
        from django.contrib.auth import get_user_model
        from types import SimpleNamespace
        from user.models import UserProfile
        from ..analytics.archive import seal_eligible_days
        from ..analytics.archive_worker import process_one
        from ..analytics.day_projection import project_day
        from ..analytics.models import ResidentAnalyticsWork
        from .archive_days import validate_archive_days

        User = get_user_model()
        user = User.objects.create_user(username='combat_imm_admin', password='pw')
        UserProfile.objects.update_or_create(user=user, defaults={'userid': 'combat-owner'})

        sample_rules = {'slot': 'weapon', 'grip': 'one_handed', 'jobs': ['adventurer'], 'required_level': 1}
        EquipmentInstance.objects.filter(actor_id=self.agent.pk).update(rules=sample_rules)

        # Two completed runs on the same unsealed day (yesterday, unsealed) with a checkpoint between them.
        run1, target_day = self._create_completed_run(101, days_ago=1, monster_id='monster.slime', killed=True)
        with transaction.atomic():
            cp = append_checkpoint(self.profile)
        self.assertIsNotNone(cp)
        CombatFact.objects.filter(pk=cp.pk).update(created_at=run1.ended_at + timedelta(minutes=1))

        run2, _ = self._create_completed_run(102, days_ago=1, monster_id='monster.wolf', killed=True)
        CombatFact.objects.filter(exploration_id=run2.pk).update(created_at=run1.ended_at + timedelta(minutes=5))
        Exploration.objects.filter(pk=run2.pk).update(
            created_at=run1.ended_at + timedelta(minutes=5),
            ended_at=run1.ended_at + timedelta(minutes=35),
        )
        AdventureParty.objects.filter(pk='party-102').update(
            created_at=run1.ended_at + timedelta(minutes=5),
            ends_at=run1.ended_at + timedelta(minutes=35),
        )
        CombatEncounter.objects.filter(exploration_id=run2.pk).update(
            started_at=run1.ended_at + timedelta(minutes=5),
            ended_at=run1.ended_at + timedelta(minutes=20),
        )

        req = SimpleNamespace(user=user)
        before_day = project_day(req, 'combat-owner', target_day, include_daily=True)

        # Archive immediately WITHOUT sealing target_day first (keep latest 1 battle = run2, retire run1).
        res = archive_combat_history(owner='combat-owner', keep_battles=1, now=self.now)
        self.assertNotIn('archive_blocked', res)
        self.assertEqual(res['runs_retired'], 1)
        self.assertFalse(Exploration.objects.filter(pk=run1.pk).exists())
        self.assertTrue(Exploration.objects.filter(pk=run2.pk).exists())

        chain = CombatIntegrity.objects.get(pk=self.agent.pk)
        self.assertIn(target_day.isoformat(), chain.archive_days)
        validate_archive_days(chain.archive_days)

        # Day projection after archiving run1 matches pre-archive projection identically!
        after_day = project_day(req, 'combat-owner', target_day, include_daily=True)
        self.assertEqual(after_day['combat'][self.agent.pk]['explorations'], before_day['combat'][self.agent.pk]['explorations'])
        self.assertEqual(after_day['combat'][self.agent.pk]['kills'], before_day['combat'][self.agent.pk]['kills'])
        self.assertEqual(after_day['combat'][self.agent.pk]['experience'], before_day['combat'][self.agent.pk]['experience'])
        self.assertEqual(after_day['combat'][self.agent.pk]['monsters'], before_day['combat'][self.agent.pk]['monsters'])
        self.assertEqual(after_day['outcomes']['explorations'], before_day['outcomes']['explorations'])
        self.assertEqual(after_day['wins'], before_day['wins'])

        # Once target_day is computed & sealed, CombatIntegrity.archive_days automatically prunes target_day.
        ResidentAnalyticsWork.objects.filter(owner_id='combat-owner', day=target_day).update(
            dirty=True, sealed=False, after=self.now - timedelta(seconds=5),
        )
        for _ in range(10):
            if not process_one():
                break
        sealed_res = seal_eligible_days(owner='combat-owner', cutoff_days=1, now=self.now)
        self.assertEqual(sealed_res['sealed'], 1)
        chain.refresh_from_db()
        self.assertNotIn(target_day.isoformat(), chain.archive_days)

        with self.assertRaises(ValueError):
            validate_archive_days({'not-a-date': {}})

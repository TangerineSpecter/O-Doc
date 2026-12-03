"""Tests for deep battle-count-based combat archiving and lossless discovery preservation."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TransactionTestCase
from django.utils import timezone

from system_settings.models import Agent, SyncEntityState
from system_settings.sync_state import canonical_hash
from user.models import UserProfile
from utils.sync_policy import SyncError
from ..analytics.archive import identity as analytics_identity
from ..analytics.models import ARCHIVE_VERSION, ResidentAnalyticsDay, ResidentAnalyticsWork
from ..life_time import SHANGHAI, local_time, storage_time
from .analytics_models import CombatPartyCoverage, CombatPartyDay, CombatPartySettlement
from .deep_archive import archive_combat_history
from .facts import append as append_fact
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
        contribution = {'residents': {}, 'events': [], 'keyed': [], 'articles': {'authors': {}, 'senders': {}, 'rows': []},
                        'ledger': [], 'outcomes': {}, 'destinations': {}, 'wins': {}, 'notes': [],
                        'fishing': [], 'lottery': {}, 'combat': {}}
        dig = canonical_hash([ARCHIVE_VERSION, 'combat-owner', day.isoformat(), contribution])
        ResidentAnalyticsDay.objects.update_or_create(
            pk=pk, defaults={'owner_id': 'combat-owner', 'day': day, 'version': ARCHIVE_VERSION,
                             'contribution': contribution, 'digest': dig, 'sealed': True, 'sealed_at': timezone.now()},
        )
        ResidentAnalyticsWork.objects.update_or_create(
            pk=pk, defaults={'owner_id': 'combat-owner', 'day': day, 'verified_digest': dig, 'dirty': False, 'sealed': True},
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
            id=party_id, owner_id='combat-owner', content={'party_id': party_id, 'owner_id': 'combat-owner', 'runs': [], 'kills': []},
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
            f1 = append_fact(self.profile, f'depart-{index}', 'depart', {'dungeon_id': 'dungeon.meadow'}, run)
            f2 = append_fact(self.profile, f'pause-{index}', 'pause', {}, run)
            f3 = append_fact(self.profile, f'resume-{index}', 'resume', {}, run)
        CombatFact.objects.filter(pk__in=[f1.pk, f2.pk, f3.pk]).update(created_at=at)
        return run, day

    def test_deep_archive_rolls_back_when_projected_snapshot_is_invalid(self):
        days = []
        for idx in range(1, 7):
            _, day = self._create_completed_run(idx, days_ago=15 - idx, monster_id=f'monster.m{idx}', killed=(idx % 2 == 1))
            days.append(day)

        old_at = storage_time(datetime.combine(days[0], time(12, 0), SHANGHAI))
        sold_eq = EquipmentInstance.objects.create(
            id='eq-sold-old', owner_id='combat-owner', actor_id=self.agent.pk,
            catalog_id=self.profile.catalog_id, template_id='equip.sword',
            snapshot={'name': '旧长剑', 'slot': 'weapon'}, value=Decimal('12'), sold=True,
        )
        EquipmentInstance.objects.filter(pk=sold_eq.pk).update(created_at=old_at, updated_at=old_at)
        owned_eq = EquipmentInstance.objects.create(
            id='eq-owned', owner_id='combat-owner', actor_id=self.agent.pk,
            catalog_id=self.profile.catalog_id, template_id='equip.axe',
            snapshot={'name': '战斧', 'slot': 'weapon'}, value=Decimal('20'), sold=False,
        )
        # Recompute chain frame after adding equipment directly.
        from .facts import frame_digest
        CombatIntegrity.objects.filter(pk=self.agent.pk).update(frame=frame_digest(self.agent.pk))

        before_profile = profile_view('combat-owner', self.agent)

        # Before sealing, nothing is retired.
        blocked = archive_combat_history(owner='combat-owner', dry_run=True, now=self.now)
        self.assertEqual(blocked['runs_retired'], 0)
        self.assertEqual(blocked['unsealed_skipped'], 3)

        for day in days:
            self._seal_day(day)

        preview = archive_combat_history(owner='combat-owner', dry_run=True, now=self.now)
        self.assertEqual(preview['runs_retired'], 3)
        self.assertGreater(preview['facts_deleted'], 0)
        old_integrity = CombatIntegrity.objects.values().get(pk=self.agent.pk)
        with patch('system_settings.agent_world.combat.retention_cleanup._snapshot', return_value=[]), patch(
            'system_settings.agent_world.combat.sync.validate_source',
            side_effect=(None, SyncError('快照缺少战斗检查点')),
        ) as validate:
            outcome = archive_combat_history(owner='combat-owner', now=self.now)

        self.assertTrue(outcome['archive_blocked'])
        self.assertEqual(validate.call_count, 2)
        self.assertEqual(Exploration.objects.count(), 6)
        self.assertEqual(AdventureParty.objects.count(), 6)
        self.assertTrue(EquipmentInstance.objects.filter(pk=owned_eq.pk).exists())
        self.assertTrue(EquipmentInstance.objects.filter(pk=sold_eq.pk).exists())
        self.assertTrue(SyncEntityState.objects.filter(object_pk='run-1').exists())
        self.assertEqual(CombatIntegrity.objects.values().get(pk=self.agent.pk), old_integrity)
        self.assertEqual(profile_view('combat-owner', self.agent)['discoveries'], before_profile['discoveries'])

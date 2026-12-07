"""Tests for ResidentAnalyticsDay sealing and PostgreSQL trigger immunity."""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from system_settings.models import Agent
from user.models import UserProfile
from ..life_time import SHANGHAI, local_time, storage_time
from ..models import WorldLedger
from .archive import identity, read_report, seal_eligible_days
from .archive_worker import process_one
from .models import ResidentAnalyticsDay, ResidentAnalyticsWork


class AnalyticsSealArchiveTests(TransactionTestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username='seal_admin', password='pw')
        UserProfile.objects.update_or_create(user=self.user, defaults={'userid': 'seal-owner'})
        self.agent = Agent.objects.create(id='seal-agent-1', name='封账居民')
        self.now = local_time()
        self.old_day = self.now.date() - timedelta(days=10)
        self.old_at = storage_time(datetime.combine(self.old_day, time(12, 0), SHANGHAI))

    def _drain_worker(self):
        ResidentAnalyticsWork.objects.filter(dirty=True, sealed=False).update(after=timezone.now() - timedelta(seconds=1))
        for _ in range(20):
            if not process_one():
                break

    def test_seal_protects_history_from_raw_deletion_and_restores_without_work(self):
        WorldLedger.objects.create(
            id='seal-ledger-1',
            agent_id=self.agent.pk,
            agent_name=self.agent.name,
            kind='post',
            amount=Decimal('88.50'),
            created_at=self.old_at,
        )

        pending = read_report('seal-owner', self.old_day, self.old_day, '')
        self.assertTrue(pending.get('archivePending'))
        self._drain_worker()

        before = read_report('seal-owner', self.old_day, self.old_day, '')
        self.assertEqual(before['overview']['income'], '88.50')

        sealed_res = seal_eligible_days(owner='seal-owner', cutoff_days=2, now=self.now)
        self.assertEqual(sealed_res['sealed'], 1)
        day_row = ResidentAnalyticsDay.objects.get(pk=identity('seal-owner', self.old_day))
        work_row = ResidentAnalyticsWork.objects.get(pk=identity('seal-owner', self.old_day))
        self.assertTrue(day_row.sealed)
        self.assertTrue(work_row.sealed)

        # Delete raw source row for the sealed day; PG triggers must NOT dirty or wipe verified_digest.
        WorldLedger.objects.filter(pk='seal-ledger-1').delete()
        work_row.refresh_from_db()
        self.assertFalse(work_row.dirty)
        self.assertEqual(work_row.verified_digest, day_row.digest)
        self.assertTrue(work_row.sealed)

        after_delete = read_report('seal-owner', self.old_day, self.old_day, '')
        self.assertEqual(after_delete['overview']['income'], '88.50')

        # Simulate fresh device restore: ResidentAnalyticsWork is empty, only sealed ResidentAnalyticsDay exists.
        ResidentAnalyticsWork.objects.all().delete()
        restored_read = read_report('seal-owner', self.old_day, self.old_day, '')
        self.assertNotIn('archivePending', restored_read)
        self.assertEqual(restored_read['overview']['income'], '88.50')
        if connection.vendor == 'postgresql':
            # Opening carry-over rows must also not dirty unsealed days.
            self.assertFalse(ResidentAnalyticsWork.objects.filter(day=self.old_day, dirty=True).exists())

    def test_open_lottery_does_not_block_sealing_and_draw_refreshes_sealed_day(self):
        from ..lottery_models import LotteryRound, LotteryTicket
        from ..lottery_rules import RULES
        from .archive import is_valid_day_digest, refresh_settled_lottery_days

        draw_at = self.old_at + timedelta(days=3)
        lottery_round = LotteryRound.objects.create(
            id='lottery:seal-owner:1',
            owner_id='seal-owner',
            sequence=1,
            opens_at=self.old_at - timedelta(hours=1),
            closes_at=draw_at - timedelta(minutes=5),
            draws_at=draw_at,
            rules=dict(RULES),
            status='open',
            settled_at=None,
        )
        LotteryTicket.objects.create(
            id='ticket-seal-1',
            round=lottery_round,
            owner_id='seal-owner',
            actor_id=self.agent.pk,
            actor_name=self.agent.name,
            life_item_id='li-lot-1',
            purchase_key='pk-lot-1',
            ordinal=0,
            numbers=[1, 2, 3],
            created_at=self.old_at,
        )
        WorldLedger.objects.create(
            id='seal-lottery-buy-1',
            agent_id=self.agent.pk,
            agent_name=self.agent.name,
            kind='lottery',
            amount=Decimal('-50.00'),
            created_at=self.old_at,
            snapshot={'owner_id': 'seal-owner', 'lottery_kind': 'purchase', 'round_id': lottery_round.pk},
        )

        read_report('seal-owner', self.old_day, self.old_day, '')
        self._drain_worker()

        before = read_report('seal-owner', self.old_day, self.old_day, '')
        self.assertEqual(before['lotteryStatistics']['overview']['pendingTickets'], 1)
        self.assertEqual(before['lotteryStatistics']['overview']['settledTickets'], 0)
        self.assertEqual(before['lotteryStatistics']['overview']['expense'], '50.00')

        # Open multi-day LotteryRound must NOT block daily sealing.
        sealed_res = seal_eligible_days(owner='seal-owner', cutoff_days=1, now=self.now)
        self.assertEqual(sealed_res['sealed'], 1)
        self.assertEqual(sealed_res['skipped_open'], 0)

        # Simulate raw ledger pruning after seal; frozen expense must remain intact after lottery refresh.
        WorldLedger.objects.filter(pk='seal-lottery-buy-1').delete()

        # Settle the lottery round later and refresh sealed days.
        LotteryRound.objects.filter(pk=lottery_round.pk).update(
            status='settled',
            settled_at=draw_at,
            result={'winning_numbers': [1, 2, 3], 'carry_out': '0.00'},
        )
        ref = refresh_settled_lottery_days(owner='seal-owner', round_ids={lottery_round.pk})
        self.assertEqual(ref['refreshed'], 1)

        day_row = ResidentAnalyticsDay.objects.get(pk=identity('seal-owner', self.old_day))
        work_row = ResidentAnalyticsWork.objects.get(pk=identity('seal-owner', self.old_day))
        self.assertTrue(is_valid_day_digest(day_row))
        self.assertEqual(work_row.verified_digest, day_row.digest)

        after = read_report('seal-owner', self.old_day, self.old_day, '')
        self.assertEqual(after['lotteryStatistics']['overview']['pendingTickets'], 0)
        self.assertEqual(after['lotteryStatistics']['overview']['settledTickets'], 1)
        self.assertEqual(after['lotteryStatistics']['overview']['winningTickets'], 1)
        self.assertEqual(after['lotteryStatistics']['overview']['firstTickets'], 1)
        self.assertEqual(after['lotteryStatistics']['overview']['expense'], '50.00')

        # Second refresh is strictly idempotent.
        self.assertEqual(refresh_settled_lottery_days(owner='seal-owner')['refreshed'], 0)

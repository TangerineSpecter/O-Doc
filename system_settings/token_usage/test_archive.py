"""Tests for Token usage daily rollup archiving, dual-source queries, exports, and sync scope."""
import json
from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from system_settings.agent_world.life_time import SHANGHAI, local_time, storage_time
from system_settings.models import SyncEntityState
from system_settings.sync_state import LOCAL_ONLY_MODEL_LABELS, canonical_hash
from user.models import UserProfile
from utils.sync_merge import merge_records
from utils.sync_models import SnapshotModels
from .archive import archive_token_usage_batch
from .models import AgentTokenUsage, AgentTokenUsageDaily
from .views import TokenUsageView


class TokenUsageArchiveTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username='tok_admin', password='pw')
        UserProfile.objects.update_or_create(user=self.user, defaults={'userid': 'tok-owner'})
        self.factory = APIRequestFactory()
        self.now = local_time()
        self.old_day = self.now.date() - timedelta(days=40)
        self.recent_day = self.now.date() - timedelta(days=2)

        old_at = storage_time(datetime.combine(self.old_day, time(10, 0), SHANGHAI))
        recent_at = storage_time(datetime.combine(self.recent_day, time(11, 0), SHANGHAI))

        # 4 aged requests: 2 assigned (1 large + 1 decision on same record), 1 unassigned large, 1 incomplete
        AgentTokenUsage.objects.create(
            id='old-1', owner_key='tok-owner', agent_key='ag-1', agent_name='居民甲',
            task_key='task-1', task_name='市场任务', record_key='rec-1', purpose='market',
            model_key='gpt-4o', model_name='gpt-4o', provider_key='openai', provider_name='OpenAI',
            device_id='dev-1', status='success', usage_complete=True,
            input_tokens=100, output_tokens=50, total_tokens=150, started_at=old_at,
        )
        AgentTokenUsage.objects.create(
            id='old-2', owner_key='tok-owner', agent_key='ag-1', agent_name='居民甲',
            task_key='task-1', task_name='市场任务', record_key='rec-1', purpose='market',
            model_key='decision:fast', model_name='jev-fast', provider_key='decision:local', provider_name='TypeSafe JEV',
            device_id='dev-1', status='success', usage_complete=True,
            input_tokens=40, output_tokens=10, total_tokens=50, started_at=old_at + timedelta(minutes=1),
        )
        AgentTokenUsage.objects.create(
            id='old-3', owner_key='tok-owner', agent_key='ag-2', agent_name='居民乙',
            task_key='', task_name='', record_key='', purpose='combat_preparation',
            model_key='gpt-4o', model_name='gpt-4o', provider_key='openai', provider_name='OpenAI',
            device_id='dev-1', status='success', usage_complete=True,
            input_tokens=200, output_tokens=100, total_tokens=300, started_at=old_at + timedelta(minutes=5),
        )
        AgentTokenUsage.objects.create(
            id='old-4', owner_key='tok-owner', agent_key='ag-2', agent_name='居民乙',
            task_key='', task_name='', record_key='', purpose='combat_preparation',
            model_key='gpt-4o', model_name='gpt-4o', provider_key='openai', provider_name='OpenAI',
            device_id='dev-1', status='running', usage_complete=False,
            input_tokens=None, output_tokens=None, total_tokens=None, started_at=old_at + timedelta(minutes=6),
        )
        # 1 recent request inside 30-day retention window
        AgentTokenUsage.objects.create(
            id='recent-1', owner_key='tok-owner', agent_key='ag-1', agent_name='居民甲',
            task_key='task-1', task_name='市场任务', record_key='rec-2', purpose='market',
            model_key='gpt-4o', model_name='gpt-4o', provider_key='openai', provider_name='OpenAI',
            device_id='dev-1', status='success', usage_complete=True,
            input_tokens=60, output_tokens=40, total_tokens=100, started_at=recent_at,
        )

    def _call(self, kind: str, params: dict):
        request = self.factory.get(f'/api/settings/agent-world/token-usage/{kind}/', params)
        force_authenticate(request, user=self.user)
        response = TokenUsageView.as_view(kind=kind)(request)
        self.assertEqual(response.status_code, 200)
        if kind == 'export':
            return json.loads(b''.join(response.streaming_content).decode('utf-8'))
        return response.data['data']

    def test_archive_preserves_exact_summary_breakdown_and_export(self):
        before_summary = self._call('summary', {'all': '1'})
        before_agent = self._call('breakdown', {'all': '1', 'group': 'agent'})
        before_task = self._call('breakdown', {'all': '1', 'group': 'task'})
        before_purpose = self._call('breakdown', {'all': '1', 'group': 'purpose'})

        dry = archive_token_usage_batch(retention_days=30, dry_run=True, now=self.now)
        self.assertEqual(dry['days_archived'], 1)
        self.assertEqual(dry['rows_deleted'], 4)
        self.assertEqual(AgentTokenUsage.objects.count(), 5)

        res = archive_token_usage_batch(retention_days=30, dry_run=False, now=self.now)
        self.assertEqual(res['days_archived'], 1)
        self.assertEqual(res['rows_deleted'], 4)
        self.assertEqual(AgentTokenUsage.objects.count(), 1)
        self.assertEqual(AgentTokenUsageDaily.objects.count(), 2)
        self.assertFalse(SyncEntityState.objects.filter(model_label='system_settings.agenttokenusage').exists())

        # Re-run is a clean idempotent no-op.
        res2 = archive_token_usage_batch(retention_days=30, dry_run=False, now=self.now)
        self.assertEqual(res2['rows_deleted'], 0)

        after_summary = self._call('summary', {'all': '1'})
        for key in ('input_tokens', 'output_tokens', 'total_tokens', 'large_model_tokens',
                    'decision_model_tokens', 'request_count', 'incomplete_count', 'execution_count'):
            self.assertEqual(after_summary[key], before_summary[key], f'mismatch on {key}')
        self.assertTrue(after_summary['detail_archived'])
        self.assertEqual(after_summary['archived_before'], (self.old_day + timedelta(days=1)).isoformat())
        self.assertEqual(len(after_summary['days']), 2)

        # Single archived day: hours is empty list, totals remain exact.
        old_day_summary = self._call('summary', {'start_date': self.old_day.isoformat(), 'end_date': self.old_day.isoformat()})
        self.assertEqual(old_day_summary['hours'], [])
        self.assertTrue(old_day_summary['detail_archived'])
        self.assertEqual(old_day_summary['total_tokens'], 500)
        self.assertEqual(old_day_summary['large_model_tokens'], 450)
        self.assertEqual(old_day_summary['decision_model_tokens'], 50)

        # Breakdown dimensions remain numerically identical.
        for label, before, group in (
            ('agent', before_agent, 'agent'),
            ('task', before_task, 'task'),
            ('purpose', before_purpose, 'purpose'),
        ):
            after = self._call('breakdown', {'all': '1', 'group': group})
            self.assertEqual(
                [(i['key'], i['total_tokens'], i['request_count'], i['large_model_tokens'], i['decision_model_tokens']) for i in after['items']],
                [(i['key'], i['total_tokens'], i['request_count'], i['large_model_tokens'], i['decision_model_tokens']) for i in before['items']],
                f'breakdown mismatch on {label}',
            )

        # Record breakdown retains unassigned summary from archived day.
        rec_breakdown = self._call('breakdown', {'all': '1', 'group': 'record'})
        self.assertEqual(len(rec_breakdown['items']), 1)
        self.assertEqual(rec_breakdown['items'][0]['key'], 'rec-2')
        self.assertIsNotNone(rec_breakdown['unassigned'])
        self.assertEqual(rec_breakdown['unassigned']['total_tokens'], 300)
        self.assertEqual(rec_breakdown['unassigned']['request_count'], 2)

        # Export includes archived_daily and full summary totals.
        exported = self._call('export', {'all': '1'})
        self.assertEqual(len(exported['requests']), 1)
        self.assertEqual(len(exported['archived_daily']), 2)
        self.assertEqual(exported['summary']['total_tokens'], 600)
        self.assertEqual(exported['summary']['request_count'], 5)

    def test_replicated_legacy_request_is_counted_once_before_and_after_archiving(self):
        replica = AgentTokenUsage.objects.get(pk='old-1')
        foreign = AgentTokenUsage.objects.get(pk='old-2')
        foreign.pk = 'other-owner-request'
        foreign.owner_key = 'other'
        foreign.save(force_insert=True)
        archive_token_usage_batch(owner='tok-owner', now=self.now)
        replica.save(force_insert=True)

        self.assertEqual(self._call('summary', {'all': '1'})['total_tokens'], 600)
        archive_token_usage_batch(owner='tok-owner', now=self.now)
        self.assertEqual(self._call('summary', {'all': '1'})['total_tokens'], 600)
        self.assertFalse(AgentTokenUsage.objects.filter(pk=replica.pk).exists())
        self.assertTrue(AgentTokenUsage.objects.filter(pk=foreign.pk).exists())

    def test_two_devices_merge_shared_and_distinct_requests(self):
        archive_token_usage_batch(owner='tok-owner', now=self.now)
        day = AgentTokenUsageDaily.objects.get(owner_key='tok-owner', task_key='task-1')
        first, second = day.request_facts.values()
        model = 'system_settings.agenttokenusagedaily'
        key = f'{model}:{day.pk}'

        def manifest(side):
            row = {'model': model, 'pk': day.pk, 'fields': {
                'request_count': 2, 'request_facts': {'shared': first, side: second},
            }}
            return {'data': [row], 'revisions': {key: {
                'hash': canonical_hash(row['fields']), 'deleted': False, 'origin_device': side,
            }}}

        local, remote = manifest('local'), manifest('remote')
        rows, revisions, summary = merge_records(None, local['data'], local['revisions'], remote)
        merged = rows[0]['fields']
        self.assertEqual(merged['request_count'], 3)
        self.assertEqual(merged['total_tokens'], first['total_tokens'] + 2 * second['total_tokens'])
        self.assertEqual(merged['execution_count'], 1)
        self.assertEqual(revisions[key]['hash'], canonical_hash(merged))
        self.assertEqual(summary['conflicts'], 0)

    def test_sync_scope_excludes_raw_usage_and_includes_daily(self):
        self.assertIn('system_settings.agenttokenusage', LOCAL_ONLY_MODEL_LABELS)
        self.assertNotIn('system_settings.agenttokenusagedaily', LOCAL_ONLY_MODEL_LABELS)
        policy = SnapshotModels(('system_settings',))
        models = set(policy.iter_target_models())
        self.assertNotIn(AgentTokenUsage, models)
        self.assertIn(AgentTokenUsageDaily, models)
        dropped = policy.drop_local_only_settings([
            {'model': 'system_settings.agenttokenusage', 'pk': 'x'},
            {'model': 'system_settings.agenttokenusagedaily', 'pk': 'y'},
        ])
        self.assertEqual(len(dropped), 1)
        self.assertEqual(dropped[0]['model'], 'system_settings.agenttokenusagedaily')

import json
from datetime import datetime, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from learning.locking import course_lock
from system_settings.models import SyncEntityState
from system_settings.token_usage.capture import Capture
from system_settings.token_usage.models import AgentTokenUsage
from user.models import UserProfile
from utils.sync_manager import NonRetryableSyncError, SyncError, SyncManager

from .insight_worker import tick
from .models import Memo, MemoInsight, MemoInsightJob
from .test_insight_analysis import report


class MemoInsightAPITests(TestCase):
    url = '/api/memo/insights'

    def setUp(self):
        self.owner = User.objects.create_user(username='insight-owner')
        UserProfile.objects.update_or_create(user=self.owner, defaults={'userid': 'insight-owner'})
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.note = Memo.objects.create(
            user_id='insight-owner', tag='工作/计划', content='此记录用来验证实际来源。',
            created_at=datetime(2026, 12, 1, 16, tzinfo=timezone.utc),
        )
        Memo.objects.create(user_id='another', tag='工作', created_at=self.note.created_at, content='他人的笔记')
        Memo.objects.create(user_id='insight-owner', tag='工作', created_at=self.note.created_at, content='已删除', is_valid=False)
        self.scope = {'startDate': '2026-12-02', 'endDate': '2026-12-02', 'tags': ['工作'], 'timeZone': 'Asia/Shanghai'}

    def create(self, request_key='a' * 32):
        with patch('memos.insight_services.AIService.get_default_client_config', return_value={'model_id': 'fixture', 'model_type': 'chat'}):
            response = self.client.post(self.url, {'scope': self.scope, 'scheme': 'themes', 'requestKey': request_key}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']['id']

    def complete(self):
        identifier = self.create()
        with patch('memos.insight_worker.AIService.get_client_config_for_model', return_value={}), patch(
            'memos.insight_worker.complete', return_value=json.dumps(report(self.note.pk)),
        ) as model:
            self.assertTrue(tick())
            model.assert_called_once()
        return identifier

    def test_scope_idempotency_and_private_sources(self):
        response = self.client.post(self.url + '/preview', self.scope, format='json')
        self.assertEqual(response.data['data']['note_count'], 1)
        identifier = self.create()
        self.assertEqual(self.create(), identifier)
        self.assertEqual(MemoInsightJob.objects.get(pk=identifier).materials[0][0]['id'], self.note.pk)
        stranger = User.objects.create_user(username='stranger')
        self.client.force_authenticate(stranger)
        self.assertEqual(self.client.get(f'{self.url}/{identifier}').status_code, 404)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.url).status_code, (401, 403))

    def test_completed_report_and_tombstone(self):
        identifier = self.complete()
        self.assertFalse(MemoInsightJob.objects.filter(pk=identifier).exists())
        self.assertEqual(MemoInsight.objects.get(pk=identifier).note_count, 1)
        self.note.is_valid = False
        self.note.save(update_fields=['is_valid'])
        detail = self.client.get(f'{self.url}/{identifier}').data['data']
        self.assertEqual(detail['available_source_ids'], [])
        self.assertEqual(detail['result']['findings'][0]['source_ids'], [self.note.pk])
        manager = SyncManager()
        stale = manager.build_snapshot_data()
        remote = {
            'data': stale,
            'meta': manager.build_snapshot_meta(data_list=stale),
            'revisions': manager._build_revision_manifest(stale),
        }
        self.assertEqual(self.client.delete(f'{self.url}/{identifier}').status_code, 200)
        record = SyncEntityState.objects.get(model_label='memos.memoinsight', object_pk=identifier)
        self.assertTrue(record.is_deleted)
        local = manager.build_snapshot_data()
        merged, revisions, _ = manager.merge_v2_data(remote, local, manager._build_revision_manifest(local), remote)
        self.assertFalse(any(row['model'] == 'memos.memoinsight' for row in merged))
        self.assertTrue(revisions[f'memos.memoinsight:{identifier}']['deleted'])
        replay = self.client.post(self.url, {'scope': self.scope, 'scheme': 'themes', 'requestKey': 'a' * 32}, format='json')
        self.assertEqual(replay.status_code, 400)

    def test_preview_and_creation_reject_the_same_batch_budget(self):
        Memo.objects.bulk_create([
            Memo(user_id='insight-owner', tag='工作', content='长' * 2000, created_at=self.note.created_at)
            for _ in range(20)
        ])
        preview = self.client.post(self.url + '/preview', self.scope, format='json')
        self.assertEqual(preview.data['data'], {'note_count': 21, 'over_budget': True})
        with patch('memos.insight_services.AIService.get_default_client_config') as model:
            create = self.client.post(self.url, {'scope': self.scope, 'scheme': 'themes', 'requestKey': 'a' * 32}, format='json')
        self.assertEqual(create.status_code, 400)
        self.assertFalse(MemoInsightJob.objects.exists())
        model.assert_not_called()

    def test_publish_shares_creation_lock_and_retry_reuses_report(self):
        with patch('memos.insight_worker.course_lock', wraps=course_lock) as lock:
            identifier = self.complete()
        lock.assert_called_once_with('memo-insight:insight-owner')
        self.assertEqual(self.create(), identifier)
        self.assertFalse(MemoInsightJob.objects.exists())

    def test_worker_records_usage_without_request_or_response_files(self):
        self.create()

        def complete_with_usage(config, prompt, **kwargs):
            capture = Capture(config)
            capture.set_request({'prompt': prompt})
            capture.counts({'input_tokens': 21, 'output_tokens': 14, 'total_tokens': 35})
            output = json.dumps(report(self.note.pk))
            capture.set_response({'content': output})
            capture.finish('completed')
            return output

        with (
            patch('memos.insight_worker.AIService.get_client_config_for_model', return_value={'model_id': 'fixture'}),
            patch('memos.insight_worker.complete', side_effect=complete_with_usage),
            patch('system_settings.token_usage.details.write') as write,
        ):
            self.assertTrue(tick())
        write.assert_not_called()
        usage = AgentTokenUsage.objects.get(purpose='memo_insight')
        self.assertEqual((usage.status, usage.total_tokens), ('completed', 35))
        self.assertTrue(MemoInsight.objects.filter(owner_id='insight-owner').exists())

    def test_legacy_devices_cannot_read_or_overwrite_new_snapshots(self):
        self.complete()
        manager = SyncManager()
        rows = manager.build_snapshot_data()
        meta = manager.build_snapshot_meta(data_list=rows)
        self.assertIn('memos.memoinsight', {row['model'] for row in rows})
        self.assertTrue(manager.is_remote_version_newer(meta['app_version'], '1.7.4'))
        manager.validate_remote_snapshot_version({**meta, 'app_version': '1.7.4'})
        with patch.object(SyncManager, 'get_current_app_version', return_value='1.7.4'):
            for allow_older in (False, True):
                with self.subTest(allow_older=allow_older), self.assertRaises(NonRetryableSyncError):
                    manager.validate_remote_snapshot_version(meta, allow_older=allow_older)
            with self.assertRaises(SyncError):
                manager.validate_import_snapshot_version(meta)

    def test_snapshot_import_excludes_runtime_and_restores_completed_report(self):
        manager = SyncManager()
        old_snapshot = manager.build_snapshot_data()
        old_meta = manager.build_snapshot_meta(data_list=old_snapshot)
        identifier = self.complete()
        active_id = self.create('b' * 32)
        data = manager.build_snapshot_data()
        meta = manager.build_snapshot_meta(data_list=data)
        self.assertIn(identifier, {row['pk'] for row in data if row['model'] == 'memos.memoinsight'})
        self.assertFalse(any(row['model'] == 'memos.memoinsightjob' for row in data))
        with self.assertRaises(SyncError):
            manager.apply_snapshot_data(data + [{'model': 'memos.memoinsightjob', 'pk': active_id, 'fields': {}}], meta)
        with patch('memos.insight_worker.complete') as model:
            manager.apply_snapshot_data(data, meta)
            self.assertFalse(tick())
            model.assert_not_called()
        self.assertEqual(MemoInsightJob.objects.get(pk=active_id).materials, [])
        self.assertTrue(MemoInsight.objects.filter(pk=identifier).exists())
        manager.apply_snapshot_data(old_snapshot, old_meta)

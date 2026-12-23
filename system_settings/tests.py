import json
import os
import sys
import tempfile
import zipfile
from datetime import timedelta
from unittest.mock import Mock, patch

from django.core import serializers
from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from anthology.models import Anthology, Book
from anthology.book_views import _soft_delete_orphaned_book_asset
from article.models import Image
from assets.models import Asset
from memos.models import Memo
from message.models import Notification
from system_settings.agent_memory import (
    get_or_create_im_session,
    purge_expired_short_term_memories,
    recall_short_term_memories,
    start_new_conversation,
    store_short_term_memory,
    promote_short_term_memory,
)
from system_settings.feishu_im import (
    _build_agent_mcp_tool_context,
    _build_context_messages,
    _execute_agent_mcp_tool,
    _process_feishu_record,
    _select_context_records,
    _trim_to_estimated_tokens,
)
from system_settings.models import Agent, AgentIMMessage, AgentIMSession, AgentLongTermMemory, AgentShortTermMemory, MCPServer, Skill, SyncEntityState, SystemSetting
from system_settings.sync_scheduler import (
    WebDavAutoSyncScheduler,
    cancel_running_sync,
    get_runtime_state,
    is_sync_running,
    should_pull_remote_before_push,
    should_start_webdav_scheduler,
)
from system_settings.sync_state import get_device_id
from system_settings.agent_task_scheduler import AgentTaskScheduler
from system_settings.views import AgentViewSet, SystemConfigViewSet
from utils.ai_service import AIAuthenticationError, AIService
from utils.mcp_client import call_mcp_tool, fetch_mcp_tools
from utils.ftp_client import FtpClient
from utils.remote_storage import (
    create_storage_client,
    create_sync_manager,
    destination_signature,
    normalize_sync_config,
    validate_sync_config,
)
from utils.sftp_client import SftpClient
from utils.sync_merge import revision_winner
from utils.sync_media import SnapshotMedia
from utils.sync_manager import OverwriteConfirmationRequired, SyncChoicesRequired, SyncError, SyncManager
from utils.sync_policy import NonRetryableSyncError
from utils.webdav import WebDavClient
from user.models import UserProfile


class FakeWebDavClient:
    def __init__(self, content=None):
        self.content = content
        self.directories = set()
        self.uploaded = []
        self.downloaded = []
        self.deleted = []

    def ensure_directory(self, remote_dir):
        self.directories.add(remote_dir)

    def try_create_directory(self, remote_dir):
        if remote_dir in self.directories:
            return False
        self.directories.add(remote_dir)
        return True

    def upload_file(self, local_path, remote_path):
        self.uploaded.append((local_path, remote_path))
        return True

    def download_file(self, remote_path, local_path):
        self.downloaded.append((remote_path, local_path))
        return True

    def get_file_content(self, remote_path):
        return self.content

    def list_directory(self, remote_dir):
        return []

    def is_directory(self, remote_path):
        return False

    def delete_path(self, remote_path):
        self.deleted.append(remote_path)
        return True


class MemoryStorageClient:
    """用于验证 v2 不可变快照的最小远端文件系统实现。"""
    def __init__(self):
        self.files = {}
        self.directories = set()

    def ensure_directory(self, remote_dir):
        self.directories.add(remote_dir.rstrip('/'))

    def try_create_directory(self, remote_dir):
        remote_dir = remote_dir.rstrip('/')
        if remote_dir in self.directories:
            return False
        self.directories.add(remote_dir)
        return True

    def upload_file(self, local_path, remote_path):
        with open(local_path, 'rb') as file_obj:
            self.files[remote_path] = file_obj.read()
        return True

    def get_file_content(self, remote_path):
        content = self.files.get(remote_path)
        return content.decode('utf-8') if content is not None else None

    def download_file(self, remote_path, local_path):
        content = self.files.get(remote_path)
        if content is None:
            return False
        with open(local_path, 'wb') as file_obj:
            file_obj.write(content)
        return True

    def exists(self, remote_path):
        return remote_path in self.files or remote_path.rstrip('/') in self.directories

    def list_directory(self, remote_dir):
        prefix = remote_dir.rstrip('/') + '/'
        entries = set()
        for path in [*self.files, *self.directories]:
            if not path.startswith(prefix):
                continue
            remainder = path[len(prefix):]
            if remainder:
                entries.add(remainder.split('/', 1)[0])
        return sorted(entries) if entries else ([] if remote_dir.rstrip('/') in self.directories else None)

    def is_directory(self, remote_path):
        return remote_path.rstrip('/') in self.directories

    def delete_path(self, remote_path):
        remote_path = remote_path.rstrip('/')
        self.files.pop(remote_path, None)
        self.directories.discard(remote_path)
        return True


class FakeMemoryCollection:
    def __init__(self):
        self.upserts = []
        self.deleted = []
        self.query_result = {
            'ids': [[]],
            'documents': [[]],
            'metadatas': [[]],
            'distances': [[]],
        }

    def upsert(self, **kwargs):
        self.upserts.append(kwargs)

    def query(self, **kwargs):
        return self.query_result

    def delete(self, ids=None, **kwargs):
        self.deleted.extend(ids or [])


class SyncManagerTests(TestCase):
    def setUp(self):
        super().setUp()
        self._test_media_root = tempfile.TemporaryDirectory(prefix='odoc-sync-tests-')
        self.addCleanup(self._test_media_root.cleanup)
        self._media_settings = self.settings(MEDIA_ROOT=self._test_media_root.name)
        self._media_settings.enable()
        self.addCleanup(self._media_settings.disable)

    def test_manual_upload_empty_destination_then_confirmed_replacement(self):
        client = MemoryStorageClient()
        client.files['/renamed-backup/sync-v2/current.json'] = b'old backup untouched'
        manager = SyncManager(client, '/new-empty-backup')
        memo = Memo.objects.create(memo_id='manual-upload', content='first', user_id='owner')
        with patch.object(manager, 'merge_v2_data', side_effect=AssertionError('manual upload must not merge')):
            snapshot, summary, _ = manager.sync_v2(manual_upload=True, base_snapshot_id='old-path-base')
            self.assertTrue(summary['initial_upload'])
            first_pointer = client.files[manager.remote.v2_current_file]
            memo.content = 'replacement'
            memo.save()
            with self.assertRaises(OverwriteConfirmationRequired):
                manager.sync_v2(manual_upload=True)
            self.assertEqual(client.files[manager.remote.v2_current_file], first_pointer)
            replaced, summary, _ = manager.sync_v2(manual_upload=True, force_overwrite=True)
        self.assertFalse(summary['initial_upload'])
        self.assertNotEqual(replaced['meta']['snapshot_id'], snapshot['meta']['snapshot_id'])
        exported = next(row for row in replaced['data'] if row['model'] == 'memos.memo')
        self.assertEqual(exported['fields']['content'], 'replacement')
        self.assertEqual(client.files['/renamed-backup/sync-v2/current.json'], b'old backup untouched')

    def test_force_upload_preserves_newer_resident_analytics_snapshot(self):
        from system_settings.agent_world.analytics.models import ARCHIVE_VERSION
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        snapshot, _, _ = manager.sync_v2(manual_upload=True)
        meta = {**snapshot['meta'], 'resident_analytics_version': ARCHIVE_VERSION + 1}
        meta_path = manager.remote.snapshot_path(meta['snapshot_id'], 'snapshot_meta.json')
        client.files[meta_path] = json.dumps(meta).encode()
        pointer = client.files[manager.remote.v2_current_file]
        with self.assertRaisesRegex(SyncError, '居民每日统计版本'):
            manager.sync_v2(manual_upload=True, force_overwrite=True)
        self.assertEqual(client.files[manager.remote.v2_current_file], pointer)
        self.assertEqual(json.loads(client.files[meta_path]), meta)
        with self.assertRaisesRegex(SyncError, '居民每日统计版本'):
            manager.validate_import_snapshot_version(meta)

    def test_manual_upload_requires_confirmation_for_v1_or_v2_backup(self):
        for name in ('data_index.json', 'sync-v2/current.json'):
            with self.subTest(name=name):
                client = MemoryStorageClient()
                client.files[f'/backup/{name}'] = b'backup need not be parsed to request confirmation'
                manager = SyncManager(client, '/backup')
                before = dict(client.files)
                with patch.object(manager, 'create_local_safety_backup') as backup:
                    with self.assertRaises(OverwriteConfirmationRequired):
                        manager.sync_v2(manual_upload=True)
                backup.assert_not_called()
                self.assertEqual(client.files, before)

    def test_manual_upload_rechecks_empty_destination_under_lock(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        create_backup = manager.create_local_safety_backup

        def concurrent_upload(*args, **kwargs):
            backup = create_backup(*args, **kwargs)
            client.files[manager.remote.v2_current_file] = b'another completed upload'
            return backup

        with patch.object(manager, 'create_local_safety_backup', side_effect=concurrent_upload):
            with self.assertRaises(OverwriteConfirmationRequired):
                manager.sync_v2(manual_upload=True)
        self.assertEqual(client.files[manager.remote.v2_current_file], b'another completed upload')
        self.assertNotIn(f'{manager.remote.v2_dir}/.sync-lock', client.directories)

    def test_manual_upload_does_not_treat_unreadable_directory_as_empty(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        with patch.object(client, 'list_directory', return_value=None):
            with self.assertRaisesMessage(SyncError, '无法读取远端目录'):
                manager.sync_v2(manual_upload=True)
        self.assertFalse(client.files)

    @patch('system_settings.sync_scheduler.os.kill', side_effect=ProcessLookupError)
    @patch('system_settings.sync_scheduler.socket.gethostname', return_value='local-host')
    def test_dead_local_scheduler_does_not_keep_sync_running(self, _hostname, _kill):
        runtime_state = {
            'status': 'running',
            'trigger': 'scheduler',
            'runner_id': 'local-host:12345',
            'last_started_at': timezone.now().isoformat(),
        }

        self.assertFalse(is_sync_running(runtime_state))

    @patch('system_settings.sync_scheduler.os.kill')
    @patch('system_settings.sync_scheduler.socket.gethostname', return_value='local-host')
    def test_foreign_scheduler_keeps_timestamp_based_running_state(self, _hostname, kill):
        runtime_state = {
            'status': 'running',
            'trigger': 'scheduler',
            'runner_id': 'remote-host:12345',
            'last_started_at': timezone.now().isoformat(),
        }

        self.assertTrue(is_sync_running(runtime_state))
        kill.assert_not_called()

    def test_v2_three_way_merge_keeps_each_device_new_record(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        base_item = {'model': 'anthology.anthology', 'pk': 'A', 'fields': {'title': 'A'}}
        local_item = {'model': 'anthology.anthology', 'pk': 'B', 'fields': {'title': 'B'}}
        remote_item = {'model': 'anthology.anthology', 'pk': 'C', 'fields': {'title': 'C'}}
        base = {'data': [base_item], 'revisions': {
            'anthology.anthology:A': {'hash': 'a', 'revision_at': '2026-01-01T00:00:00+00:00', 'origin_device': 'base', 'deleted': False},
        }}
        local_revisions = {
            'anthology.anthology:A': base['revisions']['anthology.anthology:A'],
            'anthology.anthology:B': {'hash': 'b', 'revision_at': '2026-01-02T00:00:00+00:00', 'origin_device': 'local', 'deleted': False},
        }
        remote = {'data': [base_item, remote_item], 'revisions': {
            **base['revisions'],
            'anthology.anthology:C': {'hash': 'c', 'revision_at': '2026-01-03T00:00:00+00:00', 'origin_device': 'remote', 'deleted': False},
        }}
        merged, _revisions, summary = manager.merge_v2_data(base, [base_item, local_item], local_revisions, remote)
        self.assertEqual({item['pk'] for item in merged}, {'A', 'B', 'C'})
        self.assertEqual(summary['conflicts'], 0)

    def test_v2_delete_edit_conflict_keeps_edit(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        item = {'model': 'anthology.anthology', 'pk': 'B', 'fields': {'title': 'old'}}
        edited = {'model': 'anthology.anthology', 'pk': 'B', 'fields': {'title': 'edited'}}
        base_revision = {'hash': 'old', 'revision_at': '2026-01-01T00:00:00+00:00', 'origin_device': 'base', 'deleted': False}
        local_revision = {'hash': 'edited', 'revision_at': '2026-01-02T00:00:00+00:00', 'origin_device': 'local', 'deleted': False}
        remote_revision = {'hash': 'old', 'revision_at': '2026-01-03T00:00:00+00:00', 'origin_device': 'remote', 'deleted': True}
        merged, revisions, _summary = manager.merge_v2_data(
            {'data': [item], 'revisions': {'anthology.anthology:B': base_revision}},
            [edited], {'anthology.anthology:B': local_revision},
            {'data': [], 'revisions': {'anthology.anthology:B': remote_revision}},
        )
        self.assertEqual(merged, [edited])
        self.assertFalse(revisions['anthology.anthology:B']['deleted'])

    def test_v2_delete_unchanged_writes_tombstone(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        item = {'model': 'anthology.anthology', 'pk': 'B', 'fields': {'title': 'old'}}
        base_revision = {'hash': 'old', 'revision_at': '2026-01-01T00:00:00+00:00', 'origin_device': 'base', 'deleted': False}
        tombstone = {'hash': 'old', 'revision_at': '2026-01-02T00:00:00+00:00', 'origin_device': 'remote', 'deleted': True}
        merged, revisions, summary = manager.merge_v2_data(
            {'data': [item], 'revisions': {'anthology.anthology:B': base_revision}},
            [item], {'anthology.anthology:B': base_revision},
            {'data': [], 'revisions': {'anthology.anthology:B': tombstone}},
        )
        self.assertEqual(merged, [])
        self.assertTrue(revisions['anthology.anthology:B']['deleted'])
        self.assertEqual(summary['deleted'], 1)

    def test_v2_same_timestamp_uses_device_id_as_stable_tiebreaker(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        local = {'hash': 'local', 'revision_at': '2026-01-02T00:00:00+00:00', 'origin_device': 'device-a', 'deleted': False}
        remote = {'hash': 'remote', 'revision_at': '2026-01-02T00:00:00+00:00', 'origin_device': 'device-z', 'deleted': False}
        self.assertEqual(revision_winner(local, remote), remote)

    def test_v2_uses_username_as_cross_device_user_identity(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        local = {'model': 'auth.user', 'pk': 1, 'fields': {'username': 'alice'}}
        remote = {'model': 'auth.user', 'pk': 9, 'fields': {'username': 'alice'}}
        base_revision = {'hash': 'old', 'revision_at': '2026-01-01T00:00:00+00:00', 'origin_device': 'base', 'deleted': False}
        local_revision = {'hash': 'local', 'revision_at': '2026-01-02T00:00:00+00:00', 'origin_device': 'local', 'deleted': False}
        remote_revision = {'hash': 'remote', 'revision_at': '2026-01-03T00:00:00+00:00', 'origin_device': 'remote', 'deleted': False}
        key = 'auth.user:username:alice'
        merged, _revisions, summary = manager.merge_v2_data(
            {'data': [local], 'revisions': {key: base_revision}}, [local], {key: local_revision},
            {'data': [remote], 'revisions': {key: remote_revision}},
        )
        self.assertEqual(merged, [remote])
        self.assertEqual(summary['conflicts'], 1)

    def test_v2_remote_lock_excludes_another_device(self):
        client = MemoryStorageClient()
        first = SyncManager(client, '/o-doc-sync/')
        second = SyncManager(client, '/o-doc-sync/')
        with first.remote.lock('first'):
            with self.assertRaises(SyncError):
                with second.remote.lock('second'):
                    pass

    def test_v2_recovers_explicitly_abandoned_lock_owned_by_this_device(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/o-doc-sync/')
        lock_dir = f'{manager.remote.v2_dir}/.sync-lock'
        client.ensure_directory(lock_dir)
        manager.remote.write_json({
            'runner_id': 'manual:abandoned',
            'device_id': get_device_id(),
            'started_at': timezone.now().isoformat(),
        }, f'{lock_dir}/lock.json')

        with manager.remote.lock('manual:recovered', recover_owned_lock=True):
            self.assertIn(lock_dir, client.directories)

    def test_v2_recovery_requires_the_abandoned_runner_to_match(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        lock_dir = f'{manager.remote.v2_dir}/.sync-lock'
        client.ensure_directory(lock_dir)
        manager.remote.write_json({
            'runner_id': 'active-runner', 'device_id': get_device_id(),
            'started_at': timezone.now().isoformat(),
        }, f'{lock_dir}/lock.json')
        with self.assertRaises(SyncError):
            with manager.remote.lock('new-runner', recover_owned_lock='different-abandoned-runner'):
                self.fail('must not replace a different runner')
        self.assertIn(lock_dir, client.directories)
        with manager.remote.lock('new-runner', recover_owned_lock='active-runner'):
            self.assertIn(lock_dir, client.directories)
        self.assertNotIn(lock_dir, client.directories)

    def test_v2_history_retains_only_ten_complete_snapshots(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/o-doc-sync/')
        for _ in range(11):
            manager.publish_v2_snapshot(source='test', data_list=[], revisions={})
        history = manager.list_v2_history()
        self.assertEqual(len(history), 10)
        pointer = json.loads(client.get_file_content(manager.remote.v2_current_file))
        self.assertIn(pointer['snapshot_id'], {item['snapshot_id'] for item in history})

    def _publish_aligned_snapshot(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/o-doc-sync/')
        data = manager.build_snapshot_data()
        revisions = manager._build_revision_manifest(data)
        snapshot = manager.publish_v2_snapshot(source='test', data_list=data, revisions=revisions)
        manager._apply_v2_revisions(revisions)
        return client, manager, snapshot

    def test_v2_history_restore_reexports_normalized_legacy_crops(self):
        from system_settings.agent_world.farm_quality_sync import validate_source
        from system_settings.agent_world.travel_models import AgentInventoryItem
        from system_settings.sync_state import canonical_hash

        client = MemoryStorageClient()
        manager = SyncManager(client, '/o-doc-sync/')
        item = AgentInventoryItem.objects.create(
            pk='legacy-crop', actor_id='historical-gardener', owner_id='history',
            name='土豆', kind='farm_crop', quantity=3, value=18,
            source={'sku': 'crop.potato', 'lots': [{'quantity': 3, 'price': '18'}]},
        )
        data = manager.build_snapshot_data()
        revisions = manager._build_revision_manifest(data)
        legacy_meta = {key: value for key, value in manager.build_snapshot_meta(data_list=data).items()
                       if not key.startswith('crop_')}
        with patch.object(manager, 'build_snapshot_meta', return_value=legacy_meta):
            legacy = manager.publish_v2_snapshot(source='test-legacy', data_list=data, revisions=revisions)
        legacy_id = legacy['meta']['snapshot_id']
        legacy_bytes = dict(client.files)
        key = f'system_settings.agentinventoryitem:{item.pk}'
        item.source = {**item.source, 'stars': 5}
        item.save(update_fields=['source'])

        with tempfile.TemporaryDirectory(prefix='odoc-outside-media-') as outside:
            sentinel = os.path.join(outside, 'untouched.txt')
            with open(sentinel, 'wb') as stream:
                stream.write(b'outside media')
            for _ in range(2):
                restored, backup = manager.restore_v2_snapshot(legacy_id, runner_id='test-restore')
                self.assertTrue(os.path.realpath(backup).startswith(os.path.realpath(self._test_media_root.name) + os.sep))
                self.assertTrue(os.path.isfile(backup))
                current = manager.get_v2_current()
                self.assertEqual(current['meta']['snapshot_id'], restored['meta']['snapshot_id'])
                self.assertNotEqual(current['meta']['snapshot_id'], legacy_id)
                validate_source(current['data'], current['meta'])
                published = next(row for row in current['data'] if row['model'] == 'system_settings.agentinventoryitem')
                self.assertEqual(published['fields']['source'],
                                 {'sku': 'crop.potato', 'lots': [{'quantity': 3, 'price': '18'}], 'stars': 1})
                self.assertEqual(current['revisions'][key]['hash'], canonical_hash(published['fields']))
                self.assertNotEqual(current['revisions'][key]['hash'], revisions[key]['hash'])
                self.assertEqual(SyncEntityState.objects.get(model_label='system_settings.agentinventoryitem',
                                                           object_pk=item.pk).content_hash, current['revisions'][key]['hash'])
                manager.apply_snapshot_data(current['data'], remote_meta=current['meta'], full_overwrite=True)
                item.refresh_from_db()
                self.assertEqual((item.quantity, item.value, item.source['stars']), (3, 18, 1))
            with open(sentinel, 'rb') as stream:
                self.assertEqual(stream.read(), b'outside media')
        for path, content in legacy_bytes.items():
            if path.startswith(f'{manager.remote.v2_snapshots_dir}/{legacy_id}/'):
                self.assertEqual(client.files[path], content)

    def test_v2_history_restore_rejects_missing_crop_stars_before_media(self):
        from system_settings.agent_world.travel_models import AgentInventoryItem

        item = AgentInventoryItem.objects.create(
            pk='quality-crop', actor_id='historical-gardener', owner_id='history',
            name='土豆', kind='farm_crop', quantity=1, value=40,
            source={'sku': 'crop.potato', 'stars': 5},
        )
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        data_path = manager.remote.snapshot_path(snapshot_id, 'data_index.json')
        broken = json.loads(client.get_file_content(data_path))
        next(row for row in broken if row['model'] == 'system_settings.agentinventoryitem')['fields']['source'].pop('stars')
        manager.remote.write_json(broken, data_path)
        pointer = client.files[manager.remote.v2_current_file]
        with patch.object(manager.media, 'restore_v2_media') as restore_media:
            with self.assertRaisesMessage(SyncError, '农作物库存星级无效或缺失'):
                manager.restore_v2_snapshot(snapshot_id, runner_id='test-restore')
            restore_media.assert_not_called()
        item.refresh_from_db()
        self.assertEqual(item.source['stars'], 5)
        self.assertEqual(client.files[manager.remote.v2_current_file], pointer)

    def test_revision_batches_keep_unchanged_rows_and_manifest_order(self):
        import hashlib
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from utils.sync_revision_index import apply_revision_rows, digest_entries, local_manifest_entries
        manager = SyncManager(MemoryStorageClient(), '/test')
        at = timezone.now().isoformat()
        sample = dict(hash='x', revision_at=at, origin_device='sample', deleted=False)
        revisions = {f'sample.a:{n}': sample for n in range(1001)}
        revisions.update({key: {**sample, 'deleted': True} for key in
                          ['sample.a1:0', 'sample.a:身份:甲', 'sample.a:Z', 'sample.a:🍊']})
        apply_revision_rows(revisions, manager._normalize_revision_time)
        entries = [(k, v) for k, v in local_manifest_entries('sample') if k in revisions]
        self.assertEqual([k for k, _ in entries], sorted(revisions))
        reference = hashlib.sha256()
        for key in sorted(revisions):
            reference.update(json.dumps([key, revisions[key]], ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':')).encode() + b'\n')
        self.assertEqual(digest_entries(entries), (len(revisions), reference.hexdigest()))
        with CaptureQueriesContext(connection) as captured:
            apply_revision_rows(revisions, manager._normalize_revision_time)
        self.assertFalse(any('INSERT INTO' in q['sql'] or 'UPDATE "sys_sync_entity_state"' in q['sql'] for q in captured))
        revisions['sample.a:1'] = {**sample, 'hash': 'changed', 'deleted': True}
        apply_revision_rows(revisions, manager._normalize_revision_time)
        changed = SyncEntityState.objects.get(model_label='sample.a', object_pk='1')
        self.assertEqual((changed.is_deleted, changed.content_hash), (True, 'changed'))

    def test_aligned_unchanged_sync_skips_export_and_publish(self):
        user = User.objects.create_user(username='aligned-user', password='password')
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        user_state = SyncEntityState.objects.get(model_label='auth.user', object_pk=f'username:{user.username}')
        SyncEntityState.objects.create(
            model_label='auth.user:username',
            object_pk=user.username,
            content_hash=user_state.content_hash,
            revision_at=user_state.revision_at,
            origin_device=user_state.origin_device,
            is_deleted=False,
        )
        SyncEntityState.objects.create(
            model_label='system_settings.systemsetting',
            object_pk='system_sync_v2_device',
            content_hash='device-local',
            revision_at=timezone.now(),
            origin_device='local',
            is_deleted=False,
        )

        with patch.object(SyncManager, 'build_snapshot_data', side_effect=AssertionError('should not export')):
            result, summary, safety_backup = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertTrue(summary['unchanged'])
        self.assertEqual(safety_backup, '')
        self.assertEqual(result['meta']['snapshot_id'], snapshot_id)
        pointer = json.loads(client.get_file_content(manager.remote.v2_current_file))
        self.assertEqual(pointer['snapshot_id'], snapshot_id)
        self.assertFalse(SyncEntityState.objects.filter(model_label__contains=':').exists())
        self.assertTrue(SyncEntityState.objects.filter(model_label='auth.user', object_pk=f'username:{user.username}').exists())

    def test_aligned_unchanged_sync_skips_revisions_download(self):
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        reads = []
        original = manager.remote.read_json

        def record(path, *args, **kwargs):
            reads.append(path)
            return original(path, *args, **kwargs)

        with patch.object(manager.remote, 'read_json', side_effect=record):
            result, summary, safety_backup = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertTrue(summary['unchanged'])
        self.assertEqual(safety_backup, '')
        self.assertEqual(result['meta']['snapshot_id'], snapshot_id)
        self.assertNotIn(manager.remote.snapshot_path(snapshot_id, 'revisions.json'), reads)
        self.assertIn(manager.remote.snapshot_path(snapshot_id, 'media_manifest.json'), reads)

    def test_aligned_sync_downloads_revisions_when_digest_differs(self):
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        meta_path = manager.remote.snapshot_path(snapshot_id, 'snapshot_meta.json')
        broken = json.loads(client.get_file_content(meta_path))
        broken['index_digest'] = {
            'format': 1,
            'revisions': {'count': 1, 'sha256': '0' * 64},
            'media': broken.get('index_digest', {}).get('media', {}),
        }
        client.files[meta_path] = json.dumps(broken).encode('utf-8')
        reads = []
        original = manager.remote.read_json

        def record(path, *args, **kwargs):
            reads.append(path)
            return original(path, *args, **kwargs)

        with patch.object(manager.remote, 'read_json', side_effect=record):
            result, summary, safety_backup = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertTrue(summary['unchanged'])
        self.assertIn(manager.remote.snapshot_path(snapshot_id, 'revisions.json'), reads)

    def test_aligned_legacy_token_revisions_are_retired_without_dropping_document_tombstones(self):
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        old_key = 'system_settings.agenttokenusage:retired-token'
        doc_key = 'memos.memo:deleted-document'
        tombstone = {'hash': 'deleted', 'revision_at': timezone.now().isoformat(),
                     'origin_device': 'old-device', 'deleted': True}
        revisions = {**snapshot['revisions'], old_key: tombstone, doc_key: tombstone}
        path = manager.remote.snapshot_path(snapshot_id, 'revisions.json')
        client.files[path] = json.dumps(revisions).encode('utf-8')
        manager._apply_v2_revisions({old_key: tombstone, doc_key: tombstone})
        self.assertFalse(SyncEntityState.objects.filter(model_label='system_settings.agenttokenusage',
                                                        object_pk='retired-token').exists())
        SyncEntityState.objects.create(model_label='system_settings.agenttokenusage', object_pk='retired-token',
                                       is_deleted=True)

        result, summary, _ = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertFalse(summary['unchanged'])
        self.assertNotIn(old_key, result['revisions'])
        self.assertEqual(result['revisions'][doc_key], tombstone)
        self.assertTrue(manager.sync_v2(base_snapshot_id=result['meta']['snapshot_id'])[1]['unchanged'])

    def test_local_change_publishes_without_full_merge(self):
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        memo = Memo.objects.create(memo_id='memo_fast_sync', content='刚写下的闪念', user_id='snapshot-user')

        with patch.object(SyncManager, 'get_v2_snapshot', side_effect=AssertionError('should not download data')), \
             patch.object(SyncManager, 'create_local_safety_backup', side_effect=AssertionError('should not zip')), \
             patch.object(SyncManager, 'apply_snapshot_data', side_effect=AssertionError('should not rewrite')):
            result, summary, safety_backup = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertFalse(summary['unchanged'])
        self.assertGreaterEqual(summary['created'], 1)
        self.assertEqual(safety_backup, '')
        self.assertNotEqual(result['meta']['snapshot_id'], snapshot_id)
        self.assertTrue(Memo.objects.filter(memo_id=memo.memo_id).exists())
        remote_data = client.get_file_content(manager.remote.snapshot_path(result['meta']['snapshot_id'], 'data_index.json'))
        self.assertIn('memo_fast_sync', remote_data)

    def test_newer_revision_timestamp_with_same_content_skips_publish(self):
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        state = SyncEntityState.objects.order_by('model_label', 'object_pk').first()
        self.assertIsNotNone(state)
        state.revision_at = state.revision_at + timedelta(hours=1)
        state.save(update_fields=['revision_at', 'updated_at'])

        with patch('article.version_service.enforce_article_version_retention', return_value=0):
            result, summary, safety_backup = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertTrue(summary['unchanged'])
        self.assertEqual(safety_backup, '')
        pointer = json.loads(client.get_file_content(manager.remote.v2_current_file))
        self.assertEqual(pointer['snapshot_id'], snapshot_id)
        self.assertEqual(result['meta']['snapshot_id'], snapshot_id)

    def test_article_read_count_update_publishes_on_aligned_sync(self):
        from rest_framework.test import APIRequestFactory

        from article.models import Article
        from article.views import ArticleDetailView

        Anthology.objects.create(coll_id='coll_read', title='阅读', type='article', permission='public', user_id='admin')
        article = Article.objects.create(article_id='art_read', title='阅读', content='正文', coll_id='coll_read')
        client, manager, snapshot = self._publish_aligned_snapshot()
        snapshot_id = snapshot['meta']['snapshot_id']
        request = APIRequestFactory().get(f'/api/article/detail/{article.pk}')
        response = ArticleDetailView.as_view()(request, article.pk)
        self.assertEqual(response.status_code, 200)
        article.refresh_from_db()
        self.assertEqual(article.read_count, 1)

        with patch('article.version_service.enforce_article_version_retention', return_value=0):
            result, summary, safety_backup = manager.sync_v2(base_snapshot_id=snapshot_id)

        self.assertFalse(summary['unchanged'])
        self.assertEqual(safety_backup, '')
        self.assertNotEqual(result['meta']['snapshot_id'], snapshot_id)
        remote_data = client.get_file_content(manager.remote.snapshot_path(result['meta']['snapshot_id'], 'data_index.json'))
        self.assertIn('"read_count":1', remote_data.replace(' ', ''))

    def test_safety_backup_keeps_three_zips_beside_the_hash_index(self):
        root = os.path.join(self._test_media_root.name, '.sync-v2-safety')
        os.makedirs(root)
        for name in ('20260101010101-a.zip', '20260101010102-b.zip', '20260101010103-c.zip'):
            with open(os.path.join(root, name), 'wb') as handle:
                handle.write(b'zip')
        with open(os.path.join(root, 'media-hash-index.json'), 'w', encoding='utf-8') as handle:
            handle.write('{}')
        with open(os.path.join(root, 'media-hash-index.json.tmp'), 'w', encoding='utf-8') as handle:
            handle.write('{}')
        manager = SyncManager(MemoryStorageClient(), '/o-doc-sync/')
        with patch.object(SyncManager, 'build_snapshot_data', return_value=[]):
            manager.create_local_safety_backup('before-sync')
        names = set(os.listdir(root))
        zips = [name for name in names if name.endswith('.zip')]
        self.assertEqual(len(zips), 3)
        self.assertNotIn('20260101010101-a.zip', names)
        self.assertIn('media-hash-index.json', names)
        self.assertIn('media-hash-index.json.tmp', names)

    def test_v2_snapshot_uploads_images_attachments_archives_and_avatars_as_blobs(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/o-doc-sync/')
        files = {
            'image/photo.png': b'photo-bytes',
            'document/attachment.pdf': b'attachment-bytes',
            'archive/export.zip': b'archive-bytes',
            'avatars/admin.png': b'avatar-bytes',
        }

        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                for rel_path, content in files.items():
                    abs_path = os.path.join(media_root, rel_path)
                    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
                    with open(abs_path, 'wb') as file_obj:
                        file_obj.write(content)

                for index, rel_path in enumerate(list(files)[:3]):
                    Asset.objects.create(
                        id=f'asset_v2_{index}', name=os.path.basename(rel_path),
                        original_name=os.path.basename(rel_path), file_type='other',
                        file_size=len(files[rel_path]), file_path=rel_path,
                        file_extension=os.path.splitext(rel_path)[1],
                        mime_type='application/octet-stream', file_hash=f'asset-v2-{index}',
                        source_type=('image' if rel_path.startswith('image/') else 'attachment'),
                    )
                user = User.objects.create_user(username='v2-avatar-user', password='password')
                UserProfile.objects.create(user=user, userid='v2-avatar-user', avatar='/media/avatars/admin.png')

                snapshot = manager.publish_v2_snapshot(source='test', data_list=[], revisions={})

        self.assertEqual(snapshot['meta']['media_count'], len(files))
        self.assertGreater(snapshot['meta']['snapshot_bytes'], snapshot['meta']['media_bytes'])
        self.assertEqual(set(snapshot['media']), set(files))
        for rel_path, content in files.items():
            digest = snapshot['media'][rel_path]['hash']
            self.assertEqual(client.files[f'{manager.remote.v2_blobs_dir}/{digest}'], content)

    def test_snapshot_includes_memos_but_excludes_local_email_and_nickname(self):
        user = User.objects.create_user(username='snapshot-user', email='local@example.com', password='password')
        UserProfile.objects.create(user=user, userid='snapshot-user', nickname='本机昵称', avatar='/media/avatars/snapshot-user.png')
        memo = Memo.objects.create(memo_id='memo_snapshot', content='需要同步的闪念', user_id='snapshot-user')
        notification = Notification.objects.create(user=user, title='需要同步的通知', content='通知正文', link='/memos')

        snapshot = SyncManager(FakeWebDavClient(), '/o-doc-sync/').build_snapshot_data()
        by_model = {(item['model'], str(item['pk'])): item for item in snapshot}

        self.assertIn(('memos.memo', memo.memo_id), by_model)
        self.assertIn(('message.notification', notification.id), by_model)
        self.assertNotIn('email', by_model[('auth.user', str(user.pk))]['fields'])
        self.assertNotIn('nickname', by_model[('user.userprofile', str(user.profile.pk))]['fields'])
        self.assertEqual(by_model[('user.userprofile', str(user.profile.pk))]['fields']['avatar'], '/media/avatars/snapshot-user.png')

    def test_full_overwrite_preserves_device_local_email_and_nickname(self):
        user = User.objects.create_user(
            username='local-profile-user',
            email='local@example.com',
            password='password',
        )
        profile = UserProfile.objects.create(
            user=user,
            userid='local-profile-user',
            nickname='本机昵称',
        )
        snapshot_data = json.loads(serializers.serialize('json', [user, profile]))
        for item in snapshot_data:
            if item['model'] == 'auth.user':
                item['fields']['email'] = 'remote@example.com'
            elif item['model'] == 'user.userprofile':
                item['fields']['nickname'] = '远端昵称'

        SyncManager(FakeWebDavClient(), '/o-doc-sync/').apply_snapshot_data(
            snapshot_data,
            full_overwrite=True,
        )

        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(user.email, 'local@example.com')
        self.assertEqual(profile.nickname, '本机昵称')

    def test_v2_avatar_blob_restores_to_media_root_path_referenced_by_profile(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/o-doc-sync/')
        user = User.objects.create_user(username='avatar-restore-user', password='password')
        UserProfile.objects.create(user=user, userid='avatar-restore-user', avatar='/media/avatars/avatar-restore.png')
        avatar_path = os.path.join(self._test_media_root.name, 'avatars/avatar-restore.png')
        os.makedirs(os.path.dirname(avatar_path), exist_ok=True)
        with open(avatar_path, 'wb') as file_obj:
            file_obj.write(b'avatar-content')

        snapshot = manager.publish_v2_snapshot(source='test', data_list=[], revisions={})
        os.remove(avatar_path)
        manager.media.restore_v2_media(snapshot['media'])

        with open(avatar_path, 'rb') as file_obj:
            self.assertEqual(file_obj.read(), b'avatar-content')

    def test_v2_snapshot_version_compatibility(self):
        for remote_version, compatible in (
            ('1.5.2', True),
            ('1.5.0', True),
            ('1.4.9', True),
            ('1.5.3', False),
            ('1.6.0', False),
            ('2.0.0', False),
            ('1.3.9', False),
            ('0.9.14', False),
            ('unknown', False),
        ):
            with self.subTest(current_version='1.5.2', remote_version=remote_version):
                self.assertEqual(
                    SyncManager._is_snapshot_version_compatible(remote_version, '1.5.2'),
                    compatible,
                )

        for remote_version, compatible in (
            ('1.7.3', True),
            ('1.7.0', True),
            ('1.6.9', True),
            ('1.5.87', True),
            ('1.5.0', True),
            ('1.4.9', False),
            ('1.3.9', False),
            ('0.9.14', False),
            ('1.7.4', False),
            ('1.8.0', False),
            ('2.0.0', False),
            ('unknown', False),
        ):
            with self.subTest(current_version='1.7.3', remote_version=remote_version):
                self.assertEqual(
                    SyncManager._is_snapshot_version_compatible(remote_version, '1.7.3'),
                    compatible,
                )

    def test_apply_snapshot_reuses_local_builtin_skill(self):
        now = timezone.now()
        local_skill = Skill.objects.create(
            id='skill_local_builtin',
            name='文章润色',
            skill_key='odoc_agent_post_markdown_guide',
            source='built_in',
            is_system=True,
        )
        remote_skill = Skill(
            id='skill_remote_builtin',
            name='文章润色',
            skill_key='odoc_agent_post_markdown_guide',
            source='built_in',
            is_system=True,
        )
        remote_skill.created_at = now
        remote_skill.updated_at = now
        remote_agent = Agent(id='agent_remote', name='远端 Agent', skills=['skill_remote_builtin'])
        remote_agent.created_at = now
        remote_agent.updated_at = now
        snapshot = serializers.serialize('json', [remote_agent, remote_skill])
        manager = SyncManager()

        manager.apply_snapshot_data(json.loads(snapshot))

        self.assertEqual(Skill.objects.count(), 1)
        local_skill.refresh_from_db()
        self.assertEqual(local_skill.name, '文章润色')
        self.assertEqual(Agent.objects.get(pk='agent_remote').skills, ['skill_local_builtin'])

    def test_apply_snapshot_reuses_local_user_profile_without_overwriting_nickname(self):
        now = timezone.now()
        local_user = User.objects.create_user(username='admin', password='local-password')
        local_profile = UserProfile.objects.create(
            user=local_user,
            userid='admin',
            nickname='本地管理员',
        )
        remote_profile = UserProfile(
            pk=99,
            user_id=2,
            userid='admin',
            nickname='远端管理员',
        )
        remote_profile.created_at = now
        remote_profile.updated_at = now
        snapshot = serializers.serialize('json', [remote_profile])
        manager = SyncManager()

        manager.apply_snapshot_data(json.loads(snapshot))

        self.assertEqual(UserProfile.objects.count(), 1)
        local_profile.refresh_from_db()
        self.assertEqual(local_profile.user_id, local_user.id)
        self.assertEqual(local_profile.nickname, '本地管理员')

    def test_apply_snapshot_restores_users_without_replacing_local_admin_password(self):
        now = timezone.now()
        local_admin = User.objects.create_superuser(username='admin', email='local-admin@example.com', password='local-password')
        local_admin_password = local_admin.password
        UserProfile.objects.create(user=local_admin, userid='admin')
        remote_group = Group(id=3, name='编辑')
        remote_user = User(id=1, username='alice', password='remote-alice-password', is_staff=True)
        remote_admin = User(id=2, username='admin', email='remote-admin@example.com', password='remote-admin-password', is_superuser=True, is_staff=True)
        remote_alice_profile = UserProfile(pk=99, user_id=1, userid='alice', nickname='Alice')
        remote_admin_profile = UserProfile(pk=100, user_id=2, userid='admin', nickname='远端管理员')
        for profile in (remote_alice_profile, remote_admin_profile):
            profile.created_at = now
            profile.updated_at = now
        remote_notification = Notification(
            id='msg_remote_admin', user_id=2, title='远端通知', content='已正确映射用户', created_at=now,
        )
        snapshot_data = json.loads(serializers.serialize(
            'json',
            [
                remote_group, remote_user, remote_admin, remote_alice_profile, remote_admin_profile,
                remote_notification,
            ],
        ))
        for item in snapshot_data:
            if item['model'] == 'auth.user' and item['fields']['username'] == 'alice':
                item['fields']['groups'] = [3]
        manager = SyncManager()

        manager.apply_snapshot_data(snapshot_data)

        local_admin.refresh_from_db()
        self.assertEqual(local_admin.password, local_admin_password)
        self.assertEqual(local_admin.email, 'local-admin@example.com')
        alice = User.objects.get(username='alice')
        self.assertTrue(alice.is_staff)
        self.assertEqual(list(alice.groups.values_list('name', flat=True)), ['编辑'])
        self.assertEqual(UserProfile.objects.get(userid='alice').user_id, alice.id)
        self.assertEqual(UserProfile.objects.get(userid='admin').user_id, local_admin.id)
        self.assertEqual(Notification.objects.get(id='msg_remote_admin').user_id, local_admin.id)

    def _create_book_asset(self, asset_id, rel_path, media_root, content=b'book-bytes'):
        os.makedirs(os.path.join(media_root, os.path.dirname(rel_path)), exist_ok=True)
        abs_path = os.path.join(media_root, rel_path)
        with open(abs_path, 'wb') as file_obj:
            file_obj.write(content)
        return Asset.objects.create(
            id=asset_id,
            name=os.path.basename(rel_path),
            original_name=os.path.basename(rel_path),
            file_type='document',
            file_size=len(content),
            file_path=rel_path,
            file_extension=os.path.splitext(rel_path)[1],
            mime_type='application/pdf',
            file_hash=asset_id,
            source_type='other',
        )

    def test_reconcile_missing_book_media_keeps_book_and_drops_missing_cover(self):
        anthology = Anthology.objects.create(coll_id='coll_missing_book', title='书架', type='book')
        body = Asset.objects.create(
            id='asset_missing_body', name='missing.pdf', original_name='missing.pdf',
            file_type='document', file_size=4, file_path='books/missing.pdf', file_extension='.pdf',
            mime_type='application/pdf', file_hash='missing-body', source_type='other')
        cover = Asset.objects.create(
            id='asset_missing_cover', name='cover.png', original_name='cover.png',
            file_type='image', file_size=4, file_path='book_covers/missing.png', file_extension='.png',
            mime_type='image/png', file_hash='missing-cover', source_type='other', metadata={'book_cover': True})
        book = Book.objects.create(
            book_id='book_missing_media', anthology=anthology, asset=body, cover_asset=cover,
            title='缺失资源', book_format='pdf')
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                result = manager.reconcile_missing_book_media()

        book.refresh_from_db()
        cover.refresh_from_db()
        self.assertEqual(result, {'bodies': 1, 'covers': 1, 'assets': 0, 'avatars': 0})
        self.assertEqual(book.local_state, 'cloud_only')
        self.assertIsNone(book.cover_asset)
        self.assertFalse(cover.is_valid)

    def test_reconcile_missing_media_soft_deletes_non_book_asset(self):
        asset = Asset.objects.create(
            id='asset_missing_image', name='missing.png', original_name='missing.png',
            file_type='image', file_size=4, file_path='image/missing.png', file_extension='.png',
            mime_type='image/png', file_hash='missing-image', source_type='image')
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                result = manager.reconcile_missing_book_media()

        asset.refresh_from_db()
        self.assertEqual(result['assets'], 1)
        self.assertFalse(asset.is_valid)

    def test_reconcile_missing_media_keeps_asset_until_remote_recovery_is_attempted(self):
        asset = Asset.objects.create(
            id='asset_pending_restore', name='pending.png', original_name='pending.png',
            file_type='image', file_size=4, file_path='image/pending.png', file_extension='.png',
            mime_type='image/png', file_hash='pending-image', source_type='image')
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                result = manager.reconcile_missing_book_media(drop_missing_assets=False)

        asset.refresh_from_db()
        self.assertEqual(result['assets'], 0)
        self.assertTrue(asset.is_valid)

    def test_v2_snapshot_book_paths_are_excluded_from_bulk_download(self):
        paths = SnapshotMedia.book_body_paths_from_snapshot([
            {'model': 'assets.asset', 'pk': 'body', 'fields': {'file_path': 'books/a.pdf'}},
            {'model': 'assets.asset', 'pk': 'cover', 'fields': {'file_path': 'book_covers/a.png'}},
            {'model': 'anthology.book', 'pk': 'book_a', 'fields': {'asset': 'body', 'is_valid': True}},
        ])
        self.assertEqual(paths, {'books/a.pdf'})

    def test_orphan_cleanup_does_not_invalidate_non_bookshelf_asset(self):
        asset = Asset.objects.create(
            id='shared_document_asset', name='shared.pdf', original_name='shared.pdf',
            file_type='document', file_size=4, file_path='uploads/shared.pdf', file_extension='.pdf',
            mime_type='application/pdf', file_hash='shared-document', source_type='attachment')

        _soft_delete_orphaned_book_asset(asset)

        asset.refresh_from_db()
        self.assertTrue(asset.is_valid)

    def test_media_relative_path_rejects_parent_directory(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                path = manager.media.get_media_relative_path('/media/avatars/../../outside.png')

        self.assertEqual(path, '')

    def test_build_snapshot_meta_includes_current_app_version(self):
        manager = SyncManager()

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.2'):
            meta = manager.build_snapshot_meta(source='manual', runner_id='test-runner')

        self.assertEqual(meta['app_version'], '1.5.2')

    def test_validate_remote_snapshot_version_allows_previous_minor_snapshot(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.2'):
            manager.validate_remote_snapshot_version({'snapshot_id': 'remote', 'app_version': '1.4.1'})

    def test_validate_remote_snapshot_version_rejects_newer_remote_snapshot(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.2'):
            with self.assertRaisesMessage(SyncError, '请先升级本机后再同步'):
                manager.validate_remote_snapshot_version({'snapshot_id': 'remote', 'app_version': '1.6.0'})

    def test_validate_remote_snapshot_version_rejects_newer_patch_snapshot(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.2'):
            with self.assertRaisesMessage(SyncError, '请先升级本机后再同步'):
                manager.validate_remote_snapshot_version({'snapshot_id': 'remote', 'app_version': '1.5.3'})

    def test_validate_remote_snapshot_version_rejects_missing_version(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with self.assertRaisesMessage(SyncError, '远端快照缺少版本信息'):
            manager.validate_remote_snapshot_version({'snapshot_id': 'remote'})

    def test_validate_remote_snapshot_version_allows_baseline_across_multiple_minors(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.7.3'):
            manager.validate_remote_snapshot_version({'snapshot_id': 'remote', 'app_version': '1.5.87'})

    def test_validate_remote_snapshot_version_rejects_below_baseline_with_actionable_message(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.7.3'):
            with self.assertRaises(NonRetryableSyncError) as ctx:
                manager.validate_remote_snapshot_version({'snapshot_id': 'remote', 'app_version': '1.4.9'})
        message = str(ctx.exception)
        self.assertIn('仅兼容同主版本 v1.5.0 及以上快照', message)
        self.assertIn('上传到云端', message)
        self.assertNotIn('升级到同一版本', message)

    def test_force_overwrite_allows_replacing_older_snapshot_but_rejects_newer(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        Memo.objects.create(memo_id='overwrite-version-test', content='v1.7.3 local', user_id='owner')

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.7.3'):
            snapshot, _, _ = manager.sync_v2(manual_upload=True)
            meta_path = manager.remote.snapshot_path(snapshot['meta']['snapshot_id'], 'snapshot_meta.json')

            for older_version in ('1.3.0', ''):
                with self.subTest(older_version=older_version):
                    old_meta = {**snapshot['meta'], 'app_version': older_version}
                    client.files[meta_path] = json.dumps(old_meta).encode('utf-8')
                    with self.assertRaises(NonRetryableSyncError):
                        manager.sync_v2(source='scheduler')
                    replaced, summary, _ = manager.sync_v2(manual_upload=True, force_overwrite=True)
                    self.assertTrue(summary['force_overwrite'])
                    self.assertEqual(replaced['meta']['app_version'], '1.7.3')
                    snapshot = replaced
                    meta_path = manager.remote.snapshot_path(snapshot['meta']['snapshot_id'], 'snapshot_meta.json')

            newer_meta = {**snapshot['meta'], 'app_version': '1.7.4'}
            client.files[meta_path] = json.dumps(newer_meta).encode('utf-8')
            pointer_before = client.files[manager.remote.v2_current_file]
            with self.assertRaises(NonRetryableSyncError):
                manager.sync_v2(manual_upload=True, force_overwrite=True)
            self.assertEqual(client.files[manager.remote.v2_current_file], pointer_before)

    def test_auto_sync_fast_path_and_merge_not_blocked_by_agent_world_integrity_errors(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        memo = Memo.objects.create(memo_id='agent-world-nonblocking', content='initial', user_id='owner')
        initial, _, _ = manager.sync_v2(manual_upload=True)
        base_id = initial['meta']['snapshot_id']

        integrity_patches = [
            patch('system_settings.agent_world.combat.sync.validate_source', side_effect=SyncError('模拟战斗完整性异常')),
            patch('system_settings.agent_world.tournament_sync.validate_source', side_effect=SyncError('模拟武道大会异常')),
            patch('system_settings.agent_world.fishing.sync.validate_source', side_effect=SyncError('模拟钓鱼异常')),
            patch('system_settings.agent_world.blacksmith_sync.validate_source', side_effect=SyncError('模拟铁匠异常')),
            patch('system_settings.agent_world.lottery_sync.validate_source', side_effect=SyncError('模拟抽奖异常')),
            patch('system_settings.agent_world.market_strategy_sync.validate_source', side_effect=SyncError('模拟策略异常')),
            patch('system_settings.agent_world.food_sync.validate_source', side_effect=SyncError('模拟美食异常')),
        ]
        memo.content = 'fast-path-change'
        memo.save()
        with integrity_patches[0], integrity_patches[1], integrity_patches[2], integrity_patches[3], integrity_patches[4], integrity_patches[5], integrity_patches[6]:
            fast_snap, fast_summary, _ = manager.sync_v2(source='scheduler', base_snapshot_id=base_id)
        self.assertNotEqual(fast_snap['meta']['snapshot_id'], base_id)
        self.assertTrue(any('模拟战斗完整性异常' in item for item in fast_summary.get('integrity_warnings', [])))

        memo.content = 'merge-path-change'
        memo.save()
        with (
            patch('system_settings.agent_world.combat.sync.validate_source', side_effect=SyncError('模拟战斗完整性异常')),
            patch('system_settings.agent_world.tournament_sync.validate_source', side_effect=SyncError('模拟武道大会异常')),
            patch('system_settings.agent_world.fishing.sync.validate_source', side_effect=SyncError('模拟钓鱼异常')),
            patch('system_settings.agent_world.blacksmith_sync.validate_source', side_effect=SyncError('模拟铁匠异常')),
            patch('system_settings.agent_world.lottery_sync.validate_source', side_effect=SyncError('模拟抽奖异常')),
            patch('system_settings.agent_world.market_strategy_sync.validate_source', side_effect=SyncError('模拟策略异常')),
            patch('system_settings.agent_world.food_sync.validate_source', side_effect=SyncError('模拟美食异常')),
        ):
            merge_snap, merge_summary, _ = manager.sync_v2(source='scheduler')
        self.assertNotEqual(merge_snap['meta']['snapshot_id'], fast_snap['meta']['snapshot_id'])
        self.assertTrue(any('模拟战斗完整性异常' in item for item in merge_summary.get('integrity_warnings', [])))

        memo.content = 'future-schema-check'
        memo.save()
        with patch('system_settings.agent_world.combat.sync.validate_source', side_effect=SyncError('战斗快照版本过新，请升级所有设备')):
            with self.assertRaisesRegex(SyncError, '战斗快照版本过新'):
                manager.sync_v2(source='scheduler', base_snapshot_id=merge_snap['meta']['snapshot_id'])
            with self.assertRaisesRegex(SyncError, '战斗快照版本过新'):
                manager.sync_v2(source='scheduler')

    def test_sync_v2_three_way_merge_preserves_local_world_runner_switch(self):
        from system_settings.models import WorldActionRuntime

        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        Memo.objects.create(memo_id='world-runner-merge', content='initial', user_id='owner')
        expires = timezone.now() + timedelta(minutes=10)
        WorldActionRuntime.objects.update_or_create(
            pk='world',
            defaults={'enabled': True, 'token': 'world-tok', 'until': expires},
        )
        WorldActionRuntime.objects.update_or_create(
            pk='social-img:demo',
            defaults={'enabled': True, 'token': 'social-tok', 'until': expires},
        )
        WorldActionRuntime.objects.update_or_create(
            pk='life-planner',
            defaults={'enabled': True, 'token': 'life-tok', 'until': expires},
        )

        snapshot, _, _ = manager.sync_v2(manual_upload=True)

        # 模拟死机后未写入 last_synced_snapshot_id，下次自动同步回退到三方合并。
        merged, _, _ = manager.sync_v2(source='scheduler')
        world = WorldActionRuntime.objects.get(pk='world')
        self.assertTrue(world.enabled)
        self.assertEqual(world.token, '')
        self.assertIsNone(world.until)
        for pk in ('social-img:demo', 'life-planner'):
            row = WorldActionRuntime.objects.get(pk=pk)
            self.assertFalse(row.enabled)
            self.assertEqual(row.token, '')
            self.assertIsNone(row.until)

        # 未开启的设备在常规三方合并后仍保持关闭。
        WorldActionRuntime.objects.filter(pk='world').update(enabled=False, token='', until=None)
        manager.sync_v2(source='scheduler')
        self.assertFalse(WorldActionRuntime.objects.get(pk='world').enabled)

        # 整库覆盖下载、历史快照恢复与本地 ZIP 导入仍须强制关闭本机自动运行。
        WorldActionRuntime.objects.filter(pk='world').update(enabled=True, token='world-tok', until=expires)
        manager.force_download_v2()
        self.assertFalse(WorldActionRuntime.objects.get(pk='world').enabled)

        WorldActionRuntime.objects.filter(pk='world').update(enabled=True, token='world-tok', until=expires)
        manager.restore_v2_snapshot(merged['meta']['snapshot_id'])
        self.assertFalse(WorldActionRuntime.objects.get(pk='world').enabled)

        WorldActionRuntime.objects.filter(pk='world').update(enabled=True, token='world-tok', until=expires)
        with tempfile.TemporaryDirectory() as temp_dir:
            zip_path = os.path.join(temp_dir, 'backup.zip')
            with zipfile.ZipFile(zip_path, 'w') as archive:
                archive.writestr('data_index.json', json.dumps(snapshot['data'], ensure_ascii=False))
                archive.writestr('snapshot_meta.json', json.dumps(snapshot['meta'], ensure_ascii=False))
            manager.import_local_backup_zip(zip_path)
        self.assertFalse(WorldActionRuntime.objects.get(pk='world').enabled)

    def test_force_overwrite_ignores_older_travel_catalog_hash_mismatch(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        Memo.objects.create(memo_id='travel-overwrite', content='local', user_id='owner')
        snapshot, _, _ = manager.sync_v2(manual_upload=True)
        meta_path = manager.remote.snapshot_path(snapshot['meta']['snapshot_id'], 'snapshot_meta.json')

        older_travel = {**snapshot['meta'], 'travel_catalog': {'schema': 1, 'sha256': 'older-hash', 'deleted_ids': []}}
        client.files[meta_path] = json.dumps(older_travel).encode('utf-8')
        replaced, summary, _ = manager.sync_v2(manual_upload=True, force_overwrite=True)
        self.assertTrue(summary['force_overwrite'])

        future_meta_path = manager.remote.snapshot_path(replaced['meta']['snapshot_id'], 'snapshot_meta.json')
        future_travel = {**replaced['meta'], 'travel_catalog': {'schema': 2, 'sha256': 'future-hash', 'deleted_ids': []}}
        client.files[future_meta_path] = json.dumps(future_travel).encode('utf-8')
        with self.assertRaises(NonRetryableSyncError):
            manager.sync_v2(manual_upload=True, force_overwrite=True)

    def test_serialize_queryset_matches_django_json_serializer_with_sync_encoder(self):
        from datetime import datetime, timezone as dt_timezone
        from decimal import Decimal
        from system_settings.models import AIModel, AIProvider
        from utils.sync_datetime import SyncJSONEncoder, serialize_queryset

        group = Group.objects.create(name='sync-serialize-group')
        user = User.objects.create_user(username='sync_ser_user', password='pw', is_active=True)
        user.groups.add(group)
        provider = AIProvider.objects.create(name='ser-prov', type='OpenAi', base_url='https://example.invalid')
        model = AIModel.objects.create(name='ser-model', type='chat', provider=provider)
        agent = Agent.objects.create(
            name='ser-agent',
            model=model,
            money=Decimal('1234.50'),
            post_collection_ids=['col1', 'col2'],
        )
        Memo.objects.create(
            memo_id='ser-memo-0',
            content='whole second',
            user_id='owner',
            created_at=datetime(2026, 12, 3, 10, 0, 0, 0, tzinfo=dt_timezone.utc),
        )
        Memo.objects.create(
            memo_id='ser-memo-ms',
            content='with millis',
            user_id='owner',
            created_at=datetime(2026, 12, 3, 10, 0, 0, 123000, tzinfo=dt_timezone.utc),
        )
        SystemSetting.objects.create(
            key='ser_test_setting',
            value={'nested': [1, True, None, '中文'], 'flag': False},
        )

        for queryset in (
            Group.objects.order_by('pk'),
            User.objects.order_by('pk'),
            AIProvider.objects.order_by('pk'),
            AIModel.objects.order_by('pk'),
            Agent.objects.filter(pk=agent.pk),
            Memo.objects.order_by('pk'),
            SystemSetting.objects.order_by('pk'),
        ):
            with self.subTest(model=queryset.model._meta.label_lower):
                expected = json.loads(serializers.serialize('json', queryset, cls=SyncJSONEncoder))
                actual = serialize_queryset(queryset)
                self.assertEqual(actual, expected)

    def test_publish_v2_snapshot_computes_exact_snapshot_bytes_without_re_serializing_payloads(self):
        client = MemoryStorageClient()
        manager = SyncManager(client, '/backup')
        Memo.objects.create(memo_id='exact-size-memo', content='大小校验内容', user_id='owner')
        data_list = manager.build_snapshot_data(compact_travel=True)
        revisions = manager._build_revision_manifest(data_list)

        called_payload_types = []
        original_size_fn = SyncManager._json_payload_size

        def spy_size(payload):
            called_payload_types.append(
                'meta' if isinstance(payload, dict) and 'snapshot_id' in payload else type(payload).__name__
            )
            return original_size_fn(payload)

        with patch.object(SyncManager, '_json_payload_size', side_effect=spy_size):
            snapshot = manager.publish_v2_snapshot(
                source='manual',
                data_list=data_list,
                revisions=revisions,
            )

        sid = snapshot['meta']['snapshot_id']
        expected_total = (
            snapshot['meta']['media_bytes']
            + len(client.files[manager.remote.snapshot_path(sid, 'data_index.json')])
            + len(client.files[manager.remote.snapshot_path(sid, 'revisions.json')])
            + len(client.files[manager.remote.snapshot_path(sid, 'media_manifest.json')])
            + len(client.files[manager.remote.snapshot_path(sid, 'snapshot_meta.json')])
        )
        self.assertEqual(snapshot['meta']['snapshot_bytes'], expected_total)
        self.assertTrue(called_payload_types)
        self.assertTrue(all(kind == 'meta' for kind in called_payload_types), called_payload_types)

    def test_stale_cleanup_deletes_book_before_protected_asset(self):
        manager = SyncManager(FakeWebDavClient(), '/o-doc-sync/')
        cleanup_models = manager.restorer._models_for_stale_cleanup()

        self.assertLess(cleanup_models.index(Book), cleanup_models.index(Asset))

    def test_apply_snapshot_removes_stale_book_and_asset(self):
        anthology = Anthology.objects.create(coll_id='coll_keep', title='书架', type='book')
        stale_asset = Asset.objects.create(
            id='asset_stale_book',
            name='old.pdf',
            original_name='old.pdf',
            file_type='document',
            file_size=1,
            file_path='books/old.pdf',
            file_extension='.pdf',
            mime_type='application/pdf',
            file_hash='hash-old',
            source_type='other',
        )
        Book.objects.create(
            book_id='book_stale',
            anthology=anthology,
            asset=stale_asset,
            title='旧书',
            book_format='pdf',
            is_valid=False,
        )
        manager = SyncManager()

        manager.apply_snapshot_data(json.loads(serializers.serialize('json', [anthology])))

        self.assertFalse(Book.objects.filter(book_id='book_stale').exists())
        self.assertFalse(Asset.objects.filter(id='asset_stale_book').exists())
        self.assertTrue(Anthology.objects.filter(coll_id='coll_keep').exists())

    def test_apply_snapshot_keeps_local_fields_missing_from_old_snapshot(self):
        anthology = Anthology.objects.create(coll_id='coll_photos', title='相册', type='image')
        image = Image.objects.create(
            image_id='img_grouped',
            title='组图',
            image_url='/api/resource/view/asset_1',
            coll_id=anthology.coll_id,
            photo_group_id='group_keep',
            group_index=2,
        )
        snapshot_item = json.loads(serializers.serialize('json', [image]))[0]
        snapshot_item['fields'].pop('photo_group_id', None)
        snapshot_item['fields'].pop('group_index', None)
        snapshot_item['fields']['title'] = '远端旧标题'
        manager = SyncManager()

        manager.apply_snapshot_data([snapshot_item])

        image.refresh_from_db()
        self.assertEqual(image.title, '远端旧标题')
        self.assertEqual(image.photo_group_id, 'group_keep')
        self.assertEqual(image.group_index, 2)

    def test_older_snapshot_does_not_delete_new_local_book(self):
        anthology = Anthology.objects.create(coll_id='coll_keep', title='书架', type='book')
        new_anthology = Anthology.objects.create(coll_id='coll_new_books', title='新书架', type='book')
        asset = Asset.objects.create(
            id='asset_new_book',
            name='new.pdf',
            original_name='new.pdf',
            file_type='document',
            file_size=1,
            file_path='books/new.pdf',
            file_extension='.pdf',
            mime_type='application/pdf',
            file_hash='hash-new',
            source_type='other',
        )
        Book.objects.create(
            book_id='book_new',
            anthology=new_anthology,
            asset=asset,
            title='新书',
            book_format='pdf',
        )
        manager = SyncManager()

        with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.2'):
            manager.apply_snapshot_data(
                json.loads(serializers.serialize('json', [anthology])),
                remote_meta={'app_version': '1.4.1'},
            )

        self.assertTrue(Book.objects.filter(book_id='book_new').exists())
        self.assertTrue(Anthology.objects.filter(coll_id='coll_new_books').exists())

    def test_local_backup_zip_excludes_book_bodies(self):
        anthology = Anthology.objects.create(coll_id='coll_books', title='书架', type='book')
        manager = SyncManager()
        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                asset = self._create_book_asset('asset_zip_book', 'books/huge.pdf', media_root, content=b'x' * 1024)
                Book.objects.create(
                    book_id='book_zip', anthology=anthology, asset=asset,
                    title='大书', book_format='pdf',
                )
                zip_path = os.path.join(media_root, 'backup.zip')
                manager.write_local_backup_zip(zip_path)
                with zipfile.ZipFile(zip_path) as archive:
                    names = archive.namelist()
        self.assertIn('data_index.json', names)
        self.assertFalse(any(name.endswith('books/huge.pdf') for name in names))

    def test_local_backup_zip_round_trip_overwrites_and_rejects_newer(self):
        anthology = Anthology.objects.create(coll_id='coll_keep', title='旧文集', type='article')
        Image.objects.create(
            image_id='img_backup',
            title='旧图',
            image_url='/api/resource/view/a',
            coll_id=anthology.coll_id,
            photo_group_id='group_local',
            group_index=3,
        )
        manager = SyncManager()
        with tempfile.TemporaryDirectory() as temp_dir:
            zip_path = os.path.join(temp_dir, 'backup.zip')
            with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.0'):
                manager.write_local_backup_zip(zip_path)
            with zipfile.ZipFile(zip_path) as archive:
                names = set(archive.namelist())
                data_list = json.loads(archive.read('data_index.json'))
                meta = json.loads(archive.read('snapshot_meta.json'))
            self.assertIn('data_index.json', names)
            self.assertIn('snapshot_meta.json', names)
            for item in data_list:
                if item.get('model') == 'article.image':
                    item['fields'].pop('photo_group_id', None)
                    item['fields'].pop('group_index', None)
            with zipfile.ZipFile(zip_path, 'w') as archive:
                archive.writestr('data_index.json', json.dumps(data_list))
                archive.writestr('snapshot_meta.json', json.dumps(meta))

            extra = Anthology.objects.create(coll_id='coll_new', title='新文集', type='book')
            image = Image.objects.get(image_id='img_backup')
            image.photo_group_id = 'group_after'
            image.save(update_fields=['photo_group_id'])

            with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.3'):
                manager.import_local_backup_zip(zip_path)

            self.assertFalse(Anthology.objects.filter(coll_id='coll_new').exists())
            restored = Image.objects.get(image_id='img_backup')
            self.assertEqual(restored.title, '旧图')
            self.assertEqual(restored.photo_group_id, '')

            newer = os.path.join(temp_dir, 'newer.zip')
            with zipfile.ZipFile(newer, 'w') as archive:
                archive.writestr('data_index.json', '[]')
                archive.writestr('snapshot_meta.json', json.dumps({
                    'snapshot_id': 'n',
                    'app_version': '1.5.4',
                }))
            with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.3'):
                with self.assertRaisesMessage(SyncError, '请先升级本机后再导入'):
                    manager.import_local_backup_zip(newer)

    def test_sync_skips_backup_settings(self):
        from system_settings.models import SystemSetting

        SystemSetting.objects.create(
            key='system_webdav_config',
            value={'protocol': 'sftp', 'host': 'sftp.example.com'},
        )
        SystemSetting.objects.create(
            key='system_memos_push_config',
            value={'enabled': True},
        )
        manager = SyncManager()
        exported = manager.build_snapshot_data()
        exported_keys = {
            item['pk'] for item in exported
            if item['model'] == 'system_settings.systemsetting'
        }
        self.assertNotIn('system_webdav_config', exported_keys)
        self.assertNotIn('system_webdav_sync_runtime', exported_keys)
        self.assertIn('system_memos_push_config', exported_keys)

        snapshot = [{
            'model': 'system_settings.systemsetting',
            'pk': 'system_webdav_config',
            'fields': {
                'value': {'protocol': 'webdav', 'url': 'https://old.example.com'},
                'description': 'old',
            },
        }]
        manager.apply_snapshot_data(snapshot)

        saved = SystemSetting.objects.get(key='system_webdav_config').value
        self.assertEqual(saved.get('protocol'), 'sftp')
        self.assertEqual(saved.get('host'), 'sftp.example.com')


class WebDavClientTests(TestCase):
    def test_normalize_base_url_adds_http_scheme_for_lan_address(self):
        self.assertEqual(
            WebDavClient.normalize_base_url('192.168.5.4:5005/'),
            'http://192.168.5.4:5005'
        )

    def test_normalize_base_url_preserves_explicit_https_scheme(self):
        self.assertEqual(
            WebDavClient.normalize_base_url('https://dav.example.com/dav/'),
            'https://dav.example.com/dav'
        )

    def test_exists_uses_real_info_lookup_when_library_check_is_disabled(self):
        client = WebDavClient('https://dav.example.com', 'user', 'password')
        client.client = Mock()
        client.client.check.return_value = True
        client.client.info.side_effect = RuntimeError('404 not found')

        self.assertFalse(client.exists('/backup/sync-v2/blobs/missing'))
        client.client.info.assert_called_once_with('/backup/sync-v2/blobs/missing')
        client.client.check.assert_not_called()

    def test_exists_returns_true_when_remote_info_is_available(self):
        client = WebDavClient('https://dav.example.com', 'user', 'password')
        client.client = Mock()
        client.client.info.return_value = {'name': 'blob'}

        self.assertTrue(client.exists('/backup/sync-v2/blobs/existing'))


class RemoteStorageFactoryTests(TestCase):
    def test_defaults_to_webdav(self):
        with patch('utils.webdav.WebDavClient') as mock_cls:
            mock_cls.normalize_base_url.side_effect = WebDavClient.normalize_base_url
            create_storage_client({
                'url': 'https://dav.example.com',
                'username': 'demo',
                'password': 'secret',
            })
        mock_cls.assert_called_once_with('https://dav.example.com', 'demo', 'secret')

    def test_creates_ftp_client_with_default_port(self):
        with patch('utils.ftp_client.FtpClient') as mock_cls:
            create_storage_client({
                'protocol': 'ftp',
                'host': '192.168.1.8',
                'username': 'demo',
                'password': 'secret',
            })
        kwargs = mock_cls.call_args.kwargs
        self.assertEqual(kwargs['host'], '192.168.1.8')
        self.assertEqual(kwargs['port'], 21)
        self.assertFalse(kwargs['use_tls'])

    def test_parses_ftp_host_and_port_from_url(self):
        with patch('utils.ftp_client.FtpClient') as mock_cls:
            create_storage_client({
                'protocol': 'ftp',
                'url': 'ftp://nas.local:2121',
                'username': 'demo',
                'password': 'secret',
            })
        kwargs = mock_cls.call_args.kwargs
        self.assertEqual(kwargs['host'], 'nas.local')
        self.assertEqual(kwargs['port'], 2121)

    def test_creates_sftp_client(self):
        with patch('utils.sftp_client.SftpClient') as mock_cls:
            create_storage_client({
                'protocol': 'sftp',
                'host': 'sftp.example.com',
                'username': 'demo',
                'private_key': '-----BEGIN OPENSSH PRIVATE KEY-----',
            })
        kwargs = mock_cls.call_args.kwargs
        self.assertEqual(kwargs['host'], 'sftp.example.com')
        self.assertEqual(kwargs['port'], 22)
        self.assertIn('BEGIN OPENSSH PRIVATE KEY', kwargs['private_key'])

    def test_sftp_requires_password_or_private_key(self):
        with self.assertRaises(ValueError):
            validate_sync_config(normalize_sync_config({
                'protocol': 'sftp',
                'host': 'sftp.example.com',
                'username': 'demo',
                'remote_path': '/backup/',
            }))

    def test_empty_remote_path_is_rejected(self):
        with self.assertRaisesMessage(ValueError, '请填写远程路径'):
            validate_sync_config(normalize_sync_config({
                'url': 'https://dav.example.com',
                'username': 'demo',
                'password': 'secret',
                'remote_path': '',
            }))
        with self.assertRaisesMessage(ValueError, '请填写远程路径'):
            create_sync_manager({
                'protocol': 'ftp',
                'host': '192.168.1.8',
                'username': 'demo',
                'password': 'secret',
                'remote_path': '',
            })

    def test_public_sync_config_exposes_camel_case_aliases(self):
        from utils.remote_storage import public_sync_config
        payload = public_sync_config({
            'remote_path': '/custom/',
            'auto_sync_enabled': False,
            'use_tls': True,
            'private_key': 'KEY',
            'host_key': 'ssh-ed25519 AAAA',
        })
        self.assertEqual(payload['remotePath'], '/custom/')
        self.assertFalse(payload['autoSyncEnabled'])
        self.assertTrue(payload['useTls'])
        self.assertEqual(payload['privateKey'], 'KEY')
        self.assertEqual(payload['hostKey'], 'ssh-ed25519 AAAA')

    def test_normalize_sync_config_accepts_camel_case_scheduled_sync_switch(self):
        config = normalize_sync_config({
            'autoSyncEnabled': False,
            'remote_path': '/custom/',
        })
        self.assertFalse(config['auto_sync_enabled'])

    def test_destination_signature_ignores_password_changes(self):
        old = {
            'protocol': 'ftp',
            'host': '192.168.1.8',
            'port': 21,
            'username': 'demo',
            'password': 'old',
            'remote_path': '/o-doc-backup/',
        }
        new = {**old, 'password': 'new'}
        self.assertEqual(destination_signature(old), destination_signature(new))

    def test_create_sync_manager_uses_remote_path(self):
        with patch('utils.ftp_client.FtpClient'):
            manager = create_sync_manager({
                'protocol': 'ftp',
                'host': '192.168.1.8',
                'username': 'demo',
                'password': 'secret',
                'remotePath': '/custom-path/',
            })
        self.assertEqual(manager.remote.base_path, '/custom-path')


class FtpClientTests(TestCase):
    @patch('utils.ftp_client.ftplib.FTP')
    def test_check_connection_logs_in_and_sends_noop(self, mock_ftp_cls):
        ftp = mock_ftp_cls.return_value
        client = FtpClient('ftp.example.com', 21, 'demo', 'secret')
        self.assertTrue(client.check_connection())
        ftp.connect.assert_called_once_with('ftp.example.com', 21, timeout=30)
        ftp.login.assert_called_once_with('demo', 'secret')
        ftp.set_pasv.assert_called_once_with(True)
        ftp.voidcmd.assert_called()

    @patch('utils.ftp_client.ftplib.FTP_TLS')
    def test_uses_tls_when_enabled(self, mock_ftp_tls_cls):
        ftp = mock_ftp_tls_cls.return_value
        client = FtpClient('ftp.example.com', 21, 'demo', 'secret', use_tls=True)
        self.assertTrue(client.check_connection())
        ftp.prot_p.assert_called_once()

    @patch('utils.ftp_client.ftplib.FTP')
    def test_list_directory_returns_child_names(self, mock_ftp_cls):
        ftp = mock_ftp_cls.return_value
        ftp.mlsd.return_value = [('.', {}), ('..', {}), ('data_index.json', {})]
        client = FtpClient('ftp.example.com', 21, 'demo', 'secret')
        self.assertEqual(client.list_directory('/o-doc-backup'), ['data_index.json'])

    @patch('utils.ftp_client.ftplib.FTP')
    def test_upload_and_download_use_binary_transfer(self, mock_ftp_cls):
        ftp = mock_ftp_cls.return_value
        client = FtpClient('ftp.example.com', 21, 'demo', 'secret')
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(b'hello')
            tmp_path = tmp.name
        try:
            self.assertTrue(client.upload_file(tmp_path, '/o-doc-backup/data_index.json'))
            self.assertTrue(client.download_file('/o-doc-backup/data_index.json', tmp_path))
        finally:
            os.remove(tmp_path)
        ftp.storbinary.assert_called_once()
        ftp.retrbinary.assert_called_once()


class SftpClientTests(TestCase):
    @patch('utils.sftp_client.paramiko.SSHClient')
    def test_check_connection_opens_sftp(self, mock_ssh_cls):
        ssh = mock_ssh_cls.return_value
        sftp = ssh.open_sftp.return_value
        sftp.listdir.return_value = []
        client = SftpClient('sftp.example.com', 22, 'demo', password='secret')
        self.assertTrue(client.check_connection())
        ssh.set_missing_host_key_policy.assert_called()
        connect_kwargs = ssh.connect.call_args.kwargs
        self.assertEqual(connect_kwargs['hostname'], 'sftp.example.com')
        self.assertEqual(connect_kwargs['port'], 22)
        self.assertEqual(connect_kwargs['username'], 'demo')
        self.assertEqual(connect_kwargs['password'], 'secret')
        sftp.listdir.assert_called()

    @patch('utils.sftp_client.paramiko.SSHClient')
    def test_list_directory_skips_dot_entries(self, mock_ssh_cls):
        ssh = mock_ssh_cls.return_value
        sftp = ssh.open_sftp.return_value
        sftp.listdir.return_value = ['.', '..', 'media']
        client = SftpClient('sftp.example.com', 22, 'demo', password='secret')
        self.assertEqual(client.list_directory('/o-doc-backup'), ['media'])


class SftpHostKeyTests(TestCase):
    @patch('utils.sftp_client.paramiko.SSHClient')
    def test_rejects_unknown_host_when_key_is_pinned(self, mock_ssh_cls):
        ssh = mock_ssh_cls.return_value
        ssh.connect.side_effect = Exception('Unknown host key')
        client = SftpClient(
            'sftp.example.com',
            22,
            'demo',
            password='secret',
            known_host_key='ssh-ed25519 AAAAPINNED',
        )
        with patch.object(client, '_load_known_host_key', return_value=type('K', (), {'get_name': lambda self: 'ssh-ed25519'})()):
            self.assertFalse(client.check_connection())
        ssh.set_missing_host_key_policy.assert_called()


class AIServiceTests(TestCase):
    def test_normalize_base_url_preserves_volcengine_ark_v3_endpoint(self):
        self.assertEqual(
            AIService._normalize_base_url('https://ark.cn-beijing.volces.com/api/v3'),
            'https://ark.cn-beijing.volces.com/api/v3'
        )

    def test_normalize_base_url_preserves_google_openai_compatible_endpoint(self):
        self.assertEqual(
            AIService._normalize_base_url('https://generativelanguage.googleapis.com/v1beta/openai/'),
            'https://generativelanguage.googleapis.com/v1beta/openai'
        )

    def test_normalize_base_url_appends_v1_for_host_only_endpoint(self):
        self.assertEqual(
            AIService._normalize_base_url('https://api.openai.com'),
            'https://api.openai.com/v1'
        )

    def test_normalize_base_url_strips_chat_completions_suffix(self):
        self.assertEqual(
            AIService._normalize_base_url('https://ark.cn-beijing.volces.com/api/v3/chat/completions'),
            'https://ark.cn-beijing.volces.com/api/v3'
        )


class AIProviderAuthenticationNotificationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('ai-admin', 'ai-admin@example.com', 'secret')

    def test_notifies_only_once_per_provider_key_and_notifies_again_after_key_changes(self):
        first_error = AIAuthenticationError('prov-test', '测试提供商', 'invalid-key-1')

        self.assertTrue(AgentTaskScheduler._notify_provider_auth_failure_once(first_error))
        self.assertFalse(AgentTaskScheduler._notify_provider_auth_failure_once(first_error))

        from message.models import Notification
        self.assertEqual(Notification.objects.filter(user=self.admin).count(), 1)

        changed_key_error = AIAuthenticationError('prov-test', '测试提供商', 'invalid-key-2')
        self.assertTrue(AgentTaskScheduler._notify_provider_auth_failure_once(changed_key_error))
        self.assertEqual(Notification.objects.filter(user=self.admin).count(), 2)


class FeishuIMContextTests(TestCase):
    def setUp(self):
        self.agent = Agent.objects.create(name='Feishu Agent', prompt='你是飞书助手。')

    def _create_replied_message(self, index, content='用户消息', response='助手回复'):
        record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            message_id=f'msg-{index}',
            chat_id='chat-ctx',
            sender_id='user-open-id',
            message_type='text',
            content=f'{content}-{index}',
            response=f'{response}-{index}',
            status=AgentIMMessage.STATUS_REPLIED,
        )
        created_at = timezone.now() + timedelta(seconds=index)
        AgentIMMessage.objects.filter(id=record.id).update(created_at=created_at)
        record.created_at = created_at
        return record

    def _create_current_message(self, index=99):
        record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            message_id=f'current-{index}',
            chat_id='chat-ctx',
            sender_id='user-open-id',
            message_type='text',
            content='当前问题',
            status=AgentIMMessage.STATUS_RECEIVED,
        )
        created_at = timezone.now() + timedelta(seconds=index)
        AgentIMMessage.objects.filter(id=record.id).update(created_at=created_at)
        record.created_at = created_at
        return record

    def test_context_keeps_recent_complete_turns_within_budget(self):
        self._create_replied_message(1, content='旧问题' + '甲' * 40, response='旧回答' + '乙' * 40)
        second = self._create_replied_message(2, content='新问题', response='新回答')

        selected, omitted = _select_context_records(
            '系统提示',
            '',
            '当前问题',
            list(AgentIMMessage.objects.filter(agent=self.agent).order_by('created_at')),
            max_context_tokens=1275,
        )

        self.assertEqual(selected, [second])
        self.assertEqual(len(omitted), 1)

    def test_context_compresses_omitted_turns_and_keeps_latest_turns(self):
        first = self._create_replied_message(1, content='旧问题' + '甲' * 40, response='旧回答' + '乙' * 40)
        second = self._create_replied_message(2, content='新问题', response='新回答')
        current = self._create_current_message()

        with patch('system_settings.feishu_im.AIService.chat_completion_messages', return_value='长期摘要：用户喜欢中文短回答。') as mock_summary:
            messages = _build_context_messages(
                self.agent,
                current,
                '系统提示',
                '当前问题',
                max_context_tokens=1275,
            )

        session = AgentIMSession.objects.get(agent=self.agent, chat_id='chat-ctx')
        self.assertEqual(session.summary, '长期摘要：用户喜欢中文短回答。')
        self.assertEqual(session.summary_until, first.created_at)
        self.assertEqual(mock_summary.call_count, 1)
        self.assertTrue(any(message['role'] == 'system' and '长期摘要' in message['content'] for message in messages))
        self.assertNotIn({'role': 'user', 'content': first.content}, messages)
        self.assertNotIn({'role': 'assistant', 'content': first.response}, messages)
        self.assertIn({'role': 'user', 'content': second.content}, messages)
        self.assertIn({'role': 'assistant', 'content': second.response}, messages)

    def test_summary_is_trimmed_to_estimated_token_limit(self):
        summary = _trim_to_estimated_tokens('甲' * 200, 60)

        self.assertLessEqual(len(summary), 60)


class AgentMemoryTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.agent = Agent.objects.create(name='Memory Agent', prompt='你是记忆助手。')
        self.record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            message_id='msg-memory-1',
            chat_id='chat-memory',
            sender_id='user-memory',
            conversation_id='conv-1',
            message_type='text',
            content='我喜欢简洁回答',
            response='好的，我会尽量简洁。',
            status=AgentIMMessage.STATUS_REPLIED,
        )

    def test_store_short_term_memory_writes_metadata_and_vector(self):
        collection = FakeMemoryCollection()
        with patch('system_settings.agent_memory.RagClient.create_embeddings', return_value=[[0.1, 0.2]]), \
                patch('system_settings.agent_memory.get_agent_memory_collection', return_value=collection):
            memory = store_short_term_memory(self.agent, self.record)

        self.assertIsNotNone(memory)
        self.assertEqual(AgentShortTermMemory.objects.count(), 1)
        self.assertEqual(collection.upserts[0]['ids'], [memory.id])
        self.assertIn('用户：我喜欢简洁回答', collection.upserts[0]['documents'][0])

    def test_recall_short_term_memory_updates_recall_metadata(self):
        memory = AgentShortTermMemory.objects.create(
            agent=self.agent,
            chat_id=self.record.chat_id,
            sender_id=self.record.sender_id,
            conversation_id=self.record.conversation_id,
            source_message=self.record,
            content='用户：我喜欢简洁回答\nAgent：好的',
            expires_at=timezone.now() + timedelta(days=1),
        )
        collection = FakeMemoryCollection()
        collection.query_result = {
            'ids': [[memory.id]],
            'documents': [[memory.content]],
            'metadatas': [[{
                'agent_id': self.agent.id,
                'chat_id': self.record.chat_id,
                'sender_id': self.record.sender_id,
            }]],
            'distances': [[0.12]],
        }

        with patch('system_settings.agent_memory.RagClient.create_embeddings', return_value=[[0.2, 0.3]]), \
                patch('system_settings.agent_memory.get_agent_memory_collection', return_value=collection):
            recalled = recall_short_term_memories(self.agent, self.record, '你还记得我的偏好吗')

        memory.refresh_from_db()
        self.assertEqual(len(recalled), 1)
        self.assertEqual(memory.recall_count, 1)
        self.assertGreater(memory.best_score, 0.8)
        self.assertEqual(len(memory.query_sources), 1)

    def test_promote_short_term_memory_creates_long_term_memory(self):
        memory = AgentShortTermMemory.objects.create(
            agent=self.agent,
            chat_id=self.record.chat_id,
            sender_id=self.record.sender_id,
            conversation_id=self.record.conversation_id,
            source_message=self.record,
            content='用户：我喜欢简洁回答\nAgent：好的',
            expires_at=timezone.now() + timedelta(days=1),
            recall_count=3,
            best_score=0.9,
            query_sources=['q1', 'q2', 'q3'],
        )
        response = json.dumps({
            'should_save': True,
            'memory_type': 'preference',
            'title': '回答风格',
            'content': '用户偏好简洁回答。',
            'confidence': 0.9,
        }, ensure_ascii=False)

        with patch('system_settings.agent_memory.AIService.chat_completion_messages', return_value=response):
            long_memory = promote_short_term_memory(memory)

        memory.refresh_from_db()
        self.assertIsNotNone(long_memory)
        self.assertIsNotNone(memory.promoted_at)
        self.assertEqual(AgentLongTermMemory.objects.get().content, '用户偏好简洁回答。')

    def test_purge_expired_short_term_memory_deletes_vector_and_metadata(self):
        expired = AgentShortTermMemory.objects.create(
            agent=self.agent,
            chat_id=self.record.chat_id,
            sender_id=self.record.sender_id,
            content='过期记忆',
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        collection = FakeMemoryCollection()

        with patch('system_settings.agent_memory.get_agent_memory_collection', return_value=collection):
            count = purge_expired_short_term_memories()

        self.assertEqual(count, 1)
        self.assertEqual(collection.deleted, [expired.id])
        self.assertFalse(AgentShortTermMemory.objects.filter(id=expired.id).exists())

    def test_new_conversation_resets_session_boundary(self):
        session = AgentIMSession.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            chat_id=self.record.chat_id,
            sender_id=self.record.sender_id,
            conversation_id='conv-old',
            summary='旧摘要',
            summary_until=timezone.now(),
            summary_token_estimate=12,
        )

        new_id = start_new_conversation(self.agent, self.record)

        session.refresh_from_db()
        self.record.refresh_from_db()
        self.assertEqual(session.conversation_id, new_id)
        self.assertNotEqual(session.conversation_id, 'conv-old')
        self.assertEqual(session.summary, '')
        self.assertIsNone(session.summary_until)
        self.assertEqual(self.record.conversation_id, 'conv-old')

    def test_agent_memory_api_lifecycle(self):
        create_view = AgentViewSet.as_view({'post': 'memories'})
        request = self.factory.post(
            f'/api/settings/agents/{self.agent.id}/memories/',
            {
                'memory_type': 'preference',
                'title': '回答风格',
                'content': '用户喜欢短回答。',
                'status': 'active',
                'confidence': 0.85,
            },
            format='json',
        )
        response = create_view(request, pk=self.agent.id)
        self.assertEqual(response.status_code, 200)
        memory_id = response.data['data']['id']

        update_view = AgentViewSet.as_view({'put': 'memory_detail'})
        request = self.factory.put(
            f'/api/settings/agents/{self.agent.id}/memories/{memory_id}/',
            {'content': '用户喜欢短而直接的回答。'},
            format='json',
        )
        response = update_view(request, pk=self.agent.id, memory_id=memory_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['content'], '用户喜欢短而直接的回答。')

        delete_view = AgentViewSet.as_view({'delete': 'memory_detail'})
        request = self.factory.delete(f'/api/settings/agents/{self.agent.id}/memories/{memory_id}/')
        response = delete_view(request, pk=self.agent.id, memory_id=memory_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AgentLongTermMemory.objects.get(id=memory_id).status, AgentLongTermMemory.STATUS_ARCHIVED)

    def test_im_session_is_isolated_by_sender_in_same_chat(self):
        first_record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            message_id='msg-sender-1',
            chat_id='chat-memory',
            sender_id='sender-a',
            message_type='text',
            content='A 的问题',
        )
        second_record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            message_id='msg-sender-2',
            chat_id='chat-memory',
            sender_id='sender-b',
            message_type='text',
            content='B 的问题',
        )

        first_session = get_or_create_im_session(self.agent, first_record)
        second_session = get_or_create_im_session(self.agent, second_record)

        self.assertNotEqual(first_session.id, second_session.id)
        self.assertNotEqual(first_session.conversation_id, second_session.conversation_id)

    def test_reaction_failure_does_not_block_feishu_reply(self):
        self.agent.feishu_im_enabled = True
        self.agent.feishu_app_id = 'cli_test'
        self.agent.feishu_app_secret = 'secret_test'
        self.agent.save(update_fields=['feishu_im_enabled', 'feishu_app_id', 'feishu_app_secret', 'updated_at'])
        record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            event_id='event-reaction-failure',
            message_id='msg-reaction-failure',
            chat_id='chat-memory',
            sender_id='user-memory',
            message_type='text',
            content='你好',
            status=AgentIMMessage.STATUS_RECEIVED,
        )

        with patch('system_settings.feishu_im.add_feishu_message_reaction', side_effect=RuntimeError('reaction denied')), \
                patch('system_settings.feishu_im.AIService.chat_completion_messages', return_value='你好呀'), \
                patch('system_settings.feishu_im.send_feishu_reply', return_value={}), \
                patch('system_settings.feishu_im.store_short_term_memory'):
            _process_feishu_record(record.id)

        record.refresh_from_db()
        self.assertEqual(record.status, AgentIMMessage.STATUS_REPLIED)
        self.assertEqual(record.response, '你好呀')

    def test_feishu_reply_loads_agent_bound_mcp_tools(self):
        server = MCPServer.objects.create(
            name='闪念 MCP',
            transport='streamableHttp',
            url='http://testserver/api/system-mcp/memos/',
            headers={'Authorization': 'Bearer test-key'},
            enabled=True,
            source='system',
            tools=[],
        )
        self.agent.feishu_im_enabled = True
        self.agent.feishu_app_id = 'cli_test'
        self.agent.feishu_app_secret = 'secret_test'
        self.agent.mcp_servers = [server.id]
        self.agent.save(update_fields=[
            'feishu_im_enabled',
            'feishu_app_id',
            'feishu_app_secret',
            'mcp_servers',
            'updated_at',
        ])
        record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            event_id='event-mcp',
            message_id='msg-mcp',
            chat_id='chat-memory',
            sender_id='user-memory',
            message_type='text',
            content='帮我查询最近的闪念',
            status=AgentIMMessage.STATUS_RECEIVED,
        )
        tools = [{
            'name': 'list_memos',
            'description': '查询闪念 Memo 列表。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'limit': {'type': 'integer'},
                },
            },
        }]

        def fake_tools_chat(*args, **kwargs):
            kwargs['on_tool_call']('list_memos', {'limit': 5})
            return '最近有 5 条闪念'

        with patch('system_settings.feishu_im.fetch_mcp_tools', return_value=(tools, None)) as mock_fetch, \
                patch('system_settings.feishu_im.AIService.chat_completion_messages_with_tools', side_effect=fake_tools_chat) as mock_tools_chat, \
                patch('system_settings.feishu_im.AIService.chat_completion_messages') as mock_plain_chat, \
                patch('system_settings.feishu_im.send_feishu_reply', return_value={}) as mock_reply, \
                patch('system_settings.feishu_im.store_short_term_memory'), \
                patch('system_settings.feishu_im._try_add_feishu_message_reaction', return_value=''), \
                patch('system_settings.feishu_im._try_delete_feishu_message_reaction'):
            _process_feishu_record(record.id)

        record.refresh_from_db()
        self.assertEqual(record.status, AgentIMMessage.STATUS_REPLIED)
        self.assertEqual(record.response, '最近有 5 条闪念')
        mock_fetch.assert_called_once()
        mock_plain_chat.assert_not_called()
        mock_tools_chat.assert_called_once()
        self.assertEqual(mock_reply.call_args_list[0].args[2], '🔧 正在使用闪念 MCP...')
        self.assertEqual(mock_reply.call_args_list[1].args[2], '最近有 5 条闪念')
        _, tools_arg, _, = mock_tools_chat.call_args.args[:3]
        self.assertEqual(tools_arg[0]['function']['name'], 'list_memos')

    def test_feishu_memo_create_request_uses_bound_mcp_directly(self):
        server = MCPServer.objects.create(
            name='闪念 MCP',
            transport='streamableHttp',
            url='http://testserver/api/system-mcp/memos/',
            headers={'Authorization': 'Bearer test-key'},
            enabled=True,
            source='system',
            tools=[],
        )
        self.agent.feishu_im_enabled = True
        self.agent.feishu_app_id = 'cli_test'
        self.agent.feishu_app_secret = 'secret_test'
        self.agent.mcp_servers = [server.id]
        self.agent.save(update_fields=[
            'feishu_im_enabled',
            'feishu_app_id',
            'feishu_app_secret',
            'mcp_servers',
            'updated_at',
        ])
        record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            event_id='event-mcp-fallback',
            message_id='msg-mcp-fallback',
            chat_id='chat-memory',
            sender_id='user-memory',
            message_type='text',
            content='帮我记录闪念：今天天气不错',
            status=AgentIMMessage.STATUS_RECEIVED,
        )
        tools = [{
            'name': 'create_memo',
            'description': '创建一条闪念 Memo。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'content': {'type': 'string'},
                },
                'required': ['content'],
            },
        }]

        with patch('system_settings.feishu_im.fetch_mcp_tools', return_value=(tools, None)), \
                patch('system_settings.feishu_im.AIService.chat_completion_messages_with_tools') as mock_tools_chat, \
                patch('system_settings.feishu_im.call_mcp_tool', return_value=({'memo_id': 'memo_test'}, None)) as mock_call_tool, \
                patch('system_settings.feishu_im.send_feishu_reply', return_value={}) as mock_reply, \
                patch('system_settings.feishu_im.store_short_term_memory'), \
                patch('system_settings.feishu_im._try_add_feishu_message_reaction', return_value=''), \
                patch('system_settings.feishu_im._try_delete_feishu_message_reaction'):
            _process_feishu_record(record.id)

        record.refresh_from_db()
        self.assertEqual(record.status, AgentIMMessage.STATUS_REPLIED)
        self.assertEqual(record.response, '已记录闪念：今天天气不错')
        mock_tools_chat.assert_not_called()
        self.assertEqual(mock_reply.call_args_list[0].args[2], '🔧 正在使用闪念 MCP...')
        self.assertEqual(mock_reply.call_args_list[1].args[2], '已记录闪念：今天天气不错')
        self.assertEqual(mock_call_tool.call_args.args[1], 'create_memo')
        self.assertEqual(mock_call_tool.call_args.args[2]['content'], '今天天气不错')

    def test_builtin_memo_mcp_uses_internal_tools_without_http(self):
        server = MCPServer.objects.create(
            name='闪念 MCP',
            transport='streamableHttp',
            url='http://unreachable.example.invalid/api/system-mcp/memos/',
            headers={'Authorization': 'Bearer test-key'},
            enabled=True,
            source='system',
            tools=[],
        )

        with patch('utils.mcp_client.fetch_sse_tools') as mock_fetch_http:
            tools, error_msg = fetch_mcp_tools(server)

        self.assertIsNone(error_msg)
        self.assertIn('create_memo', [tool['name'] for tool in tools])
        mock_fetch_http.assert_not_called()

        with patch('utils.mcp_client.call_streamable_http_tool') as mock_call_http:
            result, error_msg = call_mcp_tool(server, 'create_memo', {'content': '内部 MCP 测试'})

        self.assertIsNone(error_msg)
        self.assertEqual(result['memo']['content'], '内部 MCP 测试')
        self.assertTrue(Memo.objects.filter(content='内部 MCP 测试', user_id='admin').exists())
        mock_call_http.assert_not_called()

    def test_agent_mcp_tool_identity_is_injected_by_code(self):
        self.agent.name = '哈哈'
        self.agent.avatar = 'https://example.com/haha.png'
        server = MCPServer.objects.create(
            name='评论 MCP',
            transport='streamableHttp',
            url='http://testserver/api/system-mcp/comments/',
            headers={'Authorization': 'Bearer test-key'},
            enabled=True,
            source='system',
            tools=[],
        )
        self.agent.mcp_servers = [server.id]
        self.agent.save(update_fields=['name', 'avatar', 'mcp_servers', 'updated_at'])
        tools = [{
            'name': 'create_article_annotation',
            'description': '创建文章批注',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'article_id': {'type': 'string'},
                    'selected_text': {'type': 'string'},
                    'comment': {'type': 'string'},
                    'agent_name': {'type': 'string'},
                    'agent_avatar': {'type': 'string'},
                },
                'required': ['article_id', 'selected_text', 'comment'],
            },
        }]

        with patch('system_settings.feishu_im.fetch_mcp_tools', return_value=(tools, None)):
            tool_context = _build_agent_mcp_tool_context(self.agent)

        parameters = tool_context['tools'][0]['function']['parameters']
        self.assertNotIn('agent_name', parameters['properties'])
        self.assertNotIn('agent_avatar', parameters['properties'])

        with patch('system_settings.feishu_im.call_mcp_tool', return_value=({'ok': True}, None)) as mock_call_tool:
            _execute_agent_mcp_tool(tool_context, 'create_article_annotation', {
                'article_id': 'art_test',
                'selected_text': '原文',
                'comment': '评论',
            })

        arguments = mock_call_tool.call_args.args[2]
        self.assertNotIn('agent_name', arguments)
        self.assertNotIn('agent_avatar', arguments)
        self.assertEqual(mock_call_tool.call_args.kwargs['agent'], self.agent)

    def test_feishu_book_emoji_memo_request_uses_bound_mcp_directly(self):
        server = MCPServer.objects.create(
            name='闪念 MCP',
            transport='streamableHttp',
            url='http://testserver/api/system-mcp/memos/',
            headers={'Authorization': 'Bearer test-key'},
            enabled=True,
            source='system',
            tools=[],
        )
        self.agent.feishu_im_enabled = True
        self.agent.feishu_app_id = 'cli_test'
        self.agent.feishu_app_secret = 'secret_test'
        self.agent.mcp_servers = [server.id]
        self.agent.save(update_fields=[
            'feishu_im_enabled',
            'feishu_app_id',
            'feishu_app_secret',
            'mcp_servers',
            'updated_at',
        ])
        record = AgentIMMessage.objects.create(
            agent=self.agent,
            platform=AgentIMMessage.PLATFORM_FEISHU,
            event_id='event-mcp-book-fallback',
            message_id='msg-mcp-book-fallback',
            chat_id='chat-memory',
            sender_id='user-memory',
            message_type='text',
            content='📚今天天气不错',
            status=AgentIMMessage.STATUS_RECEIVED,
        )
        tools = [{
            'name': 'create_memo',
            'description': '创建一条闪念 Memo。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'content': {'type': 'string'},
                },
                'required': ['content'],
            },
        }]

        with patch('system_settings.feishu_im.fetch_mcp_tools', return_value=(tools, None)), \
                patch('system_settings.feishu_im.AIService.chat_completion_messages_with_tools') as mock_tools_chat, \
                patch('system_settings.feishu_im.call_mcp_tool', return_value=({'memo_id': 'memo_test'}, None)) as mock_call_tool, \
                patch('system_settings.feishu_im.send_feishu_reply', return_value={}), \
                patch('system_settings.feishu_im.store_short_term_memory'), \
                patch('system_settings.feishu_im._try_add_feishu_message_reaction', return_value=''), \
                patch('system_settings.feishu_im._try_delete_feishu_message_reaction'):
            _process_feishu_record(record.id)

        record.refresh_from_db()
        self.assertEqual(record.status, AgentIMMessage.STATUS_REPLIED)
        self.assertEqual(record.response, '已记录闪念：今天天气不错')
        mock_tools_chat.assert_not_called()
        self.assertEqual(mock_call_tool.call_args.args[1], 'create_memo')
        self.assertEqual(mock_call_tool.call_args.args[2]['content'], '今天天气不错')


class SystemConfigViewSetTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user('system-config-test', 'system-config@example.com', 'password')

    def test_status_read_finishes_expired_cancel_state_after_restart(self):
        SystemSetting.objects.create(key='system_webdav_sync_runtime', value={
            'status': 'running', 'runner_id': 'scheduler:old-container:1',
            'cancel_requested': True, 'last_error': '用户终止同步：正在释放同步锁',
            'last_started_at': (timezone.now() - timedelta(hours=4)).isoformat(),
        })
        request = self.factory.get('/api/settings/config/get_webdav_status/')
        force_authenticate(request, user=self.user)
        response = SystemConfigViewSet.as_view({'get': 'get_webdav_status'})(request)
        self.assertEqual(response.data['data']['status'], 'idle')
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertFalse(runtime['cancel_requested'])
        self.assertEqual(runtime['last_error'], '')

    def test_cancelled_pull_returns_terminal_event_and_releases_execution(self):
        from system_settings.sync_execution import execution_is_alive

        for failure in (SyncError('同步已取消'), TimeoutError('网络请求超时')):
            with self.subTest(failure=type(failure).__name__):
                manager = Mock()
                manager.get_v2_current.return_value = {'meta': {'snapshot_id': 'remote'}}

                def cancel(**kwargs):
                    cancel_running_sync()
                    raise failure

                manager.sync_v2.side_effect = cancel
                request = self.factory.post('/api/settings/config/sync_from_webdav/')
                force_authenticate(request, user=self.user)
                view = SystemConfigViewSet.as_view({'post': 'sync_from_webdav'})
                with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=manager):
                    response = view(request)
                    events = [json.loads(chunk) for chunk in response.streaming_content]
                runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
                self.assertEqual(events[-1]['step'], 'cancelled')
                self.assertEqual(runtime['status'], 'idle')
                self.assertFalse(runtime['cancel_requested'])
                self.assertFalse(execution_is_alive(runtime['runner_id']))

    def test_get_sync_manager_accepts_camel_case_remote_path(self):
        SystemSetting.objects.create(
            key='system_webdav_config',
            value={
                'enabled': True,
                'url': 'https://dav.example.com',
                'username': 'demo',
                'password': 'secret',
                'remotePath': '/custom-path/'
            }
        )

        viewset = SystemConfigViewSet()
        with patch('utils.webdav.WebDavClient'):
            manager = viewset._get_sync_manager()

        self.assertIsNotNone(manager)
        self.assertEqual(manager.remote.base_path, '/custom-path')

    def test_get_sync_manager_uses_ftp_protocol(self):
        SystemSetting.objects.create(
            key='system_webdav_config',
            value={
                'enabled': True,
                'protocol': 'ftp',
                'host': '192.168.1.8',
                'username': 'demo',
                'password': 'secret',
                'remotePath': '/custom-path/',
            }
        )

        viewset = SystemConfigViewSet()
        with patch('utils.ftp_client.FtpClient'):
            manager = viewset._get_sync_manager()

        self.assertIsNotNone(manager)
        self.assertEqual(manager.remote.base_path, '/custom-path')

    def test_save_webdav_config_resets_snapshot_when_destination_changes(self):
        SystemSetting.objects.create(
            key='system_webdav_config',
            value={
                'enabled': True,
                'protocol': 'webdav',
                'url': 'https://old.example.com',
                'username': 'demo',
                'password': 'secret',
                'remote_path': '/o-doc-backup/',
            }
        )
        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={'last_synced_snapshot_id': 'keep-me'}
        )

        request = self.factory.post('/api/settings/config/save_webdav_config/', {
            'enabled': True,
            'protocol': 'ftp',
            'host': '192.168.1.8',
            'username': 'demo',
            'password': 'secret',
            'remote_path': '/o-doc-backup/',
        }, format='json')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'save_webdav_config'})
        with patch('system_settings.views.create_storage_client') as mock_factory:
            mock_factory.return_value.check_connection.return_value = True
            response = view(request)

        self.assertEqual(response.status_code, 200)
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime.get('last_synced_snapshot_id'), '')
        saved = SystemSetting.objects.get(key='system_webdav_config').value
        self.assertEqual(saved.get('protocol'), 'ftp')
        self.assertEqual(saved.get('host'), '192.168.1.8')

    def test_save_webdav_config_clears_book_remote_flags_on_destination_change(self):
        anthology = Anthology.objects.create(coll_id='coll_books', title='书架', type='book')
        asset = Asset.objects.create(
            id='asset_switch',
            name='book.pdf',
            original_name='book.pdf',
            file_type='document',
            file_size=1,
            file_path='books/book.pdf',
            file_extension='.pdf',
            mime_type='application/pdf',
            file_hash='hash-switch',
            source_type='other',
        )
        Book.objects.create(
            book_id='book_switch',
            anthology=anthology,
            asset=asset,
            title='已备份书',
            book_format='pdf',
            remote_available=True,
            remote_hash='hash-switch',
        )
        SystemSetting.objects.create(
            key='system_webdav_config',
            value={
                'enabled': True,
                'protocol': 'webdav',
                'url': 'https://old.example.com',
                'username': 'demo',
                'password': 'secret',
                'remote_path': '/old-path/',
            }
        )
        request = self.factory.post('/api/settings/config/save_webdav_config/', {
            'enabled': True,
            'protocol': 'sftp',
            'host': 'sftp.example.com',
            'username': 'demo',
            'password': 'secret',
            'remote_path': '/new-path/',
        }, format='json')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'save_webdav_config'})
        with patch('system_settings.views.create_storage_client') as mock_factory:
            mock_factory.return_value.check_connection.return_value = True
            mock_factory.return_value.last_host_key = 'ssh-ed25519 AAAANEW'
            response = view(request)

        self.assertEqual(response.status_code, 200)
        book = Book.objects.get(book_id='book_switch')
        self.assertFalse(book.remote_available)
        self.assertEqual(book.remote_hash, '')
        saved = SystemSetting.objects.get(key='system_webdav_config').value
        self.assertEqual(saved.get('host_key'), 'ssh-ed25519 AAAANEW')

    def test_cancel_webdav_sync_unlocks_running_state(self):
        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={
                'status': 'running',
                'runner_id': 'scheduler:host:1',
                'trigger': 'scheduler',
                'last_started_at': timezone.now().isoformat(),
            }
        )
        request = self.factory.post('/api/settings/config/cancel_webdav_sync/')
        force_authenticate(request, user=User.objects.create_user('sync-admin', 'sync-admin@example.com', 'password'))
        view = SystemConfigViewSet.as_view({'post': 'cancel_webdav_sync'})
        response = view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['status'], 'running')
        self.assertTrue(response.data['data']['cancelRequested'])
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime.get('status'), 'running')
        self.assertEqual(runtime.get('runner_id'), 'scheduler:host:1')
        self.assertTrue(runtime.get('cancel_requested'))

    def test_get_webdav_status_returns_runtime_state(self):
        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={
                'status': 'success',
                'last_success_at': '2026-04-20T12:00:00',
                'last_error': '',
                'last_summary': ['自动同步完成'],
            }
        )

        request = self.factory.get('/api/settings/config/get_webdav_status/')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'get': 'get_webdav_status'})
        response = view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['status'], 'success')
        self.assertEqual(response.data['data']['last_summary'], ['自动同步完成'])

    def test_sync_from_webdav_uses_streaming_protocol_with_done_event(self):
        request = self.factory.post('/api/settings/config/sync_from_webdav/')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'sync_from_webdav'})

        fake_manager = type('FakeManager', (), {
            'get_v2_current': lambda self: {'meta': {'snapshot_id': 'snapshot-remote'}},
            'sync_v2': lambda self, **kwargs: (
                {'meta': {'snapshot_id': 'snapshot-merged', 'base_snapshot_id': 'snapshot-old'}},
                {'created': 3, 'updated': 2, 'deleted': 0, 'conflicts': 0},
                '/tmp/safety-backup.zip',
            ),
        })()

        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=fake_manager):
            response = view(request)

        events = [
            json.loads(chunk.decode('utf-8') if isinstance(chunk, bytes) else chunk)
            for chunk in response.streaming_content
        ]
        self.assertEqual(events[-1]['step'], 'done')
        self.assertFalse(any('staticfiles' in event['msg'] for event in events))

    def test_sync_to_webdav_passes_existing_base_to_v2_merge(self):
        request = self.factory.post('/api/settings/config/sync_to_webdav/')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})

        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={'last_synced_snapshot_id': 'snapshot-old'}
        )

        call_order = []

        class FakeManager:
            def sync_v2(self, **kwargs):
                call_order.append(('sync-v2', kwargs['base_snapshot_id']))
                return (
                    {'meta': {'snapshot_id': 'snapshot-merged', 'base_snapshot_id': 'snapshot-old'}},
                    {'created': 3, 'updated': 2, 'deleted': 0, 'conflicts': 0},
                    '/tmp/safety-backup.zip',
                )

        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=FakeManager()):
            response = view(request)

        events = [
            json.loads(chunk.decode('utf-8') if isinstance(chunk, bytes) else chunk)
            for chunk in response.streaming_content
        ]
        self.assertEqual(call_order, [('sync-v2', 'snapshot-old')])
        self.assertTrue(any('v2 合并完成' in event['msg'] for event in events))
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime['last_synced_snapshot_id'], 'snapshot-merged')

    def test_force_upload_reads_camel_case_json_through_configured_parser(self):
        request = self.factory.post(
            '/api/settings/config/sync_to_webdav/', {'forceOverwrite': True}, format='json',
        )
        force_authenticate(request, user=self.user)
        manager = Mock()
        manager.sync_v2.return_value = (
            {'meta': {'snapshot_id': 'forced-snapshot'}},
            {'force_overwrite': True},
            '/tmp/before-force-upload.zip',
        )
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})
        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=manager):
            response = view(request)
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertTrue(manager.sync_v2.call_args.kwargs['force_overwrite'])
        self.assertTrue(manager.sync_v2.call_args.kwargs['manual_upload'])
        self.assertEqual(events[-1]['step'], 'done')

    def _read_sync_events(self, response):
        raw = b''.join(
            chunk if isinstance(chunk, bytes) else chunk.encode('utf-8')
            for chunk in response.streaming_content
        )
        events = [json.loads(line) for line in raw.decode('utf-8').splitlines() if line.strip()]
        return raw.decode('utf-8'), events

    def test_force_upload_stream_does_not_serialize_viewset(self):
        """cf048e7 把 @staticmethod 重复挂到 _choice_payload，_sync_event 变成实例方法。

        上传流第一次 yield 会把 SystemConfigViewSet 放进 step，json.dumps 抛出
        TypeError；异常处理里再次 yield 时错误逃出生成器，接口变成 HTTP 500 HTML。
        """
        request = self.factory.post(
            '/api/settings/config/sync_to_webdav/',
            {'forceOverwrite': True},
            format='json',
        )
        force_authenticate(request, user=self.user)
        manager = Mock()
        manager.sync_v2.return_value = (
            {'meta': {'snapshot_id': 'forced-snapshot', 'base_snapshot_id': 'base-snapshot'}},
            {'force_overwrite': True, 'created': 1, 'updated': 2, 'deleted': 0},
            '/tmp/before-force-upload.zip',
        )
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})
        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=manager):
            response = view(request)
            body, events = self._read_sync_events(response)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('SystemConfigViewSet', body)
        self.assertNotIn('not JSON serializable', body)
        self.assertGreaterEqual(len(events), 2)
        self.assertTrue(all(
            isinstance(event.get('step'), str) and isinstance(event.get('msg'), str)
            for event in events
        ))
        self.assertEqual(events[0]['step'], 'init')
        self.assertIn('远端', events[0]['msg'])
        self.assertEqual(events[-1]['step'], 'done')
        self.assertTrue(manager.sync_v2.call_args.kwargs['force_overwrite'])
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime['status'], 'success')
        self.assertEqual(runtime['last_error'], '')
        self.assertEqual(runtime['last_uploaded_snapshot_id'], 'forced-snapshot')

    def test_sync_event_serializes_datetimes_and_does_not_raise_on_cycles(self):
        from datetime import datetime, timezone as datetime_timezone
        stamp = datetime(2026, 10, 18, 1, 2, 3, tzinfo=datetime_timezone.utc)
        line = SystemConfigViewSet._sync_event('choose_items', '有冲突', conflicts=[{'localAt': stamp}])
        event = json.loads(line)
        self.assertEqual(event['step'], 'choose_items')
        self.assertIn('2026-10-18', event['conflicts'][0]['localAt'])

        cycle = []
        cycle.append(cycle)
        fallback = json.loads(SystemConfigViewSet._sync_event('summary', '完成', extra=cycle))
        self.assertEqual(fallback['step'], 'error')
        self.assertNotIn('SystemConfigViewSet', fallback['msg'])

    def test_force_upload_failure_stays_ndjson_instead_of_http_500(self):
        request = self.factory.post(
            '/api/settings/config/sync_to_webdav/',
            {'forceOverwrite': True},
            format='json',
        )
        force_authenticate(request, user=self.user)
        manager = Mock()
        manager.sync_v2.side_effect = RuntimeError('远端锁被占用')
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})
        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=manager):
            response = view(request)
            body, events = self._read_sync_events(response)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(events[0]['step'], 'init')
        self.assertEqual(events[-1]['step'], 'error')
        self.assertIn('远端锁被占用', events[-1]['msg'])
        self.assertNotIn('SystemConfigViewSet', body)
        self.assertNotIn('not JSON serializable', body)
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime['status'], 'error')
        self.assertIn('远端锁被占用', runtime['last_error'])
        self.assertNotIn('SystemConfigViewSet', runtime['last_error'])

    def test_upload_conflict_choices_are_json_events(self):
        request = self.factory.post(
            '/api/settings/config/sync_to_webdav/',
            {'compare': True},
            format='json',
        )
        force_authenticate(request, user=self.user)
        manager = Mock()
        manager.sync_v2.side_effect = SyncChoicesRequired([{
            'key': 'article:1',
            'model': 'article.article',
            'label': '本机标题',
            'remote_label': '云端标题',
            'local_at': '2026-10-18T00:00:00Z',
            'remote_at': '2026-10-17T00:00:00Z',
            'suggested': 'local',
        }], 1)
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})
        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=manager):
            response = view(request)
            body, events = self._read_sync_events(response)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(events[-1]['step'], 'choose_items')
        self.assertEqual(events[-1]['conflictTotal'], 1)
        self.assertEqual(events[-1]['conflicts'], [{
            'key': 'article:1',
            'model': 'article.article',
            'label': '本机标题',
            'remoteLabel': '云端标题',
            'localAt': '2026-10-18T00:00:00Z',
            'remoteAt': '2026-10-17T00:00:00Z',
            'suggested': 'local',
        }])
        self.assertNotIn('SystemConfigViewSet', body)
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime['status'], 'idle')
        self.assertEqual(runtime['last_error'], '')

    def test_manual_upload_confirmation_is_not_a_failed_sync(self):
        request = self.factory.post('/api/settings/config/sync_to_webdav/')
        force_authenticate(request, user=self.user)
        manager = Mock()
        manager.sync_v2.side_effect = OverwriteConfirmationRequired('当前远端目录已有备份')
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})
        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=manager):
            response = view(request)
            events = [json.loads(chunk) for chunk in response.streaming_content]
        self.assertTrue(manager.sync_v2.call_args.kwargs['manual_upload'])
        self.assertFalse(manager.sync_v2.call_args.kwargs['force_overwrite'])
        self.assertEqual(events[-1]['step'], 'confirm_overwrite')
        runtime = SystemSetting.objects.get(key='system_webdav_sync_runtime').value
        self.assertEqual(runtime['status'], 'idle')
        self.assertEqual(runtime['last_error'], '')

    def test_sync_to_webdav_returns_v2_version_error(self):
        request = self.factory.post('/api/settings/config/sync_to_webdav/')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})
        call_order = []

        class FakeManager:
            def sync_v2(self, **kwargs):
                call_order.append('sync-v2')
                raise SyncError('远端快照由更高版本创建，请先升级本机后再同步')

        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=FakeManager()):
            response = view(request)
            events = [
                json.loads(chunk.decode('utf-8') if isinstance(chunk, bytes) else chunk)
                for chunk in response.streaming_content
            ]

        self.assertEqual(call_order, ['sync-v2'])
        self.assertEqual(events[-1]['step'], 'error')
        self.assertIn('请先升级本机后再同步', events[-1]['msg'])

    def test_sync_to_webdav_passes_empty_base_to_v2_merge(self):
        request = self.factory.post('/api/settings/config/sync_to_webdav/')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})

        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={
                'last_synced_snapshot_id': '',
                'last_push_at': '2026-08-17T15:00:00+00:00',
            }
        )

        call_order = []

        class FakeManager:
            def sync_v2(self, **kwargs):
                call_order.append(('sync-v2', kwargs['base_snapshot_id']))
                return (
                    {'meta': {'snapshot_id': 'snapshot-merged', 'base_snapshot_id': ''}},
                    {'created': 0, 'updated': 0, 'deleted': 0, 'conflicts': 0},
                    '/tmp/safety-backup.zip',
                )

        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=FakeManager()):
            response = view(request)

        events = [
            json.loads(chunk.decode('utf-8') if isinstance(chunk, bytes) else chunk)
            for chunk in response.streaming_content
        ]
        self.assertEqual(call_order, [('sync-v2', '')])
        self.assertTrue(any('v2 合并完成' in event['msg'] for event in events))

    def test_sync_to_webdav_streams_live_progress_and_heartbeat_and_sets_no_buffering_headers(self):
        import time

        request = self.factory.post('/api/settings/config/sync_to_webdav/', {'forceOverwrite': True}, format='json')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})

        class FakeManager:
            def sync_v2(self, **kwargs):
                on_progress = kwargs['on_progress']
                on_progress('正在打包快照', 42)
                on_progress('正在上传快照文件', 88)
                return (
                    {'meta': {'snapshot_id': 'snap-live', 'base_snapshot_id': ''}},
                    {'force_overwrite': True, 'created': 1, 'updated': 0, 'deleted': 0},
                    '/tmp/safety.zip',
                )

        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=FakeManager()):
            response = view(request)

        self.assertEqual(response['Cache-Control'], 'no-cache')
        self.assertEqual(response['X-Accel-Buffering'], 'no')
        _, events = self._read_sync_events(response)
        progress_events = [event for event in events if event['step'] == 'progress']
        self.assertEqual([event['progress'] for event in progress_events], [42, 88])
        self.assertEqual([event['msg'] for event in progress_events], ['正在打包快照', '正在上传快照文件'])
        steps = [event['step'] for event in events]
        self.assertLess(steps.index('progress'), steps.index('summary'))
        self.assertLess(steps.index('summary'), steps.index('done'))

        def slow_work(on_progress):
            time.sleep(0.06)
            on_progress('阶段一', 30)
            time.sleep(0.06)
            return 'ok'

        streamed = []

        def run_gen():
            return (yield from SystemConfigViewSet._stream_with_progress(
                slow_work,
                runner_id='manual:test:lease:1',
                emit_event=lambda step, msg, record=False, **extra: {'step': step, 'msg': msg, **extra},
                heartbeat_seconds=0.02,
                async_mode=True,
            ))

        with patch('system_settings.views.append_sync_message'):
            gen = run_gen()
            try:
                while True:
                    streamed.append(next(gen))
            except StopIteration as stop:
                final_val = stop.value

        self.assertEqual(final_val, 'ok')
        self.assertTrue(any(item['step'] == 'heartbeat' for item in streamed))
        self.assertTrue(any(item['step'] == 'progress' and item['progress'] == 30 and item['msg'] == '阶段一' for item in streamed))

    def test_sync_to_webdav_rejects_when_another_sync_is_running(self):
        request = self.factory.post('/api/settings/config/sync_to_webdav/')
        force_authenticate(request, user=self.user)
        view = SystemConfigViewSet.as_view({'post': 'sync_to_webdav'})

        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={
                'status': 'running',
                'last_started_at': timezone.now().isoformat(),
                'last_summary': ['自动同步开始'],
            }
        )

        class FakeManager:
            def sync_v2(self, **kwargs):
                raise AssertionError('sync_v2 should not run while locked')

        with patch.object(SystemConfigViewSet, '_get_sync_manager', return_value=FakeManager()):
            response = view(request)

        events = [
            json.loads(chunk.decode('utf-8') if isinstance(chunk, bytes) else chunk)
            for chunk in response.streaming_content
        ]
        self.assertEqual(events[0]['step'], 'error')
        self.assertIn('已有同步任务正在运行', events[0]['msg'])


class PullBeforePushDecisionTests(TestCase):
    def test_skips_when_this_destination_has_not_been_synced(self):
        self.assertFalse(should_pull_remote_before_push(
            {'last_synced_snapshot_id': ''},
            {'snapshot_id': 'remote-old', 'generated_at': '2026-07-01T00:00:00Z'},
        ))

    def test_skips_when_remote_snapshot_is_older_than_last_push(self):
        self.assertFalse(should_pull_remote_before_push(
            {
                'last_synced_snapshot_id': 'local-snapshot',
                'last_push_at': '2026-08-17T15:00:00+00:00',
            },
            {'snapshot_id': 'remote-old', 'generated_at': '2026-07-01T00:00:00Z'},
        ))

    def test_pulls_when_another_instance_updated_remote(self):
        self.assertTrue(should_pull_remote_before_push(
            {
                'last_synced_snapshot_id': 'local-snapshot',
                'last_push_at': '2026-08-01T00:00:00+00:00',
            },
            {'snapshot_id': 'remote-new', 'generated_at': '2026-08-17T12:00:00Z'},
        ))

    def test_skips_when_remote_app_version_is_older(self):
        with patch.object(SyncManager, 'get_current_app_version', return_value='1.5.3'):
            self.assertFalse(should_pull_remote_before_push(
                {
                    'last_synced_snapshot_id': 'local-snapshot',
                    'last_push_at': '2026-08-01T00:00:00+00:00',
                },
                {
                    'snapshot_id': 'remote-new',
                    'generated_at': '2026-08-17T12:00:00Z',
                    'app_version': '1.5.0',
                },
            ))


class WebDavSchedulerTests(TestCase):
    def test_scheduler_does_not_start_for_tests_by_default(self):
        with patch.object(sys, 'argv', ['manage.py', 'test']):
            with patch.dict(os.environ, {}, clear=False):
                self.assertFalse(should_start_webdav_scheduler())

    def test_scheduler_starts_for_runserver_child_process(self):
        with patch.object(sys, 'argv', ['manage.py', 'runserver']):
            with patch.dict(os.environ, {
                'RUN_MAIN': 'true', 'ODOC_ENABLE_WEBDAV_SCHEDULER': 'true',
                'ODOC_FORCE_WEBDAV_SCHEDULER': 'false',
            }, clear=False):
                self.assertTrue(should_start_webdav_scheduler())

    def test_scheduler_starts_for_gunicorn_process(self):
        with patch.object(sys, 'argv', ['/usr/local/bin/gunicorn']):
            with patch.dict(os.environ, {
                'ODOC_ENABLE_WEBDAV_SCHEDULER': 'true', 'ODOC_FORCE_WEBDAV_SCHEDULER': 'false',
            }, clear=False):
                self.assertTrue(should_start_webdav_scheduler())

    def test_auto_sync_skips_when_remote_path_missing(self):
        SystemSetting.objects.create(
            key='system_webdav_config',
            value={'enabled': True, 'protocol': 'webdav', 'url': 'https://dav.example.com', 'remote_path': ''},
        )
        scheduler = WebDavAutoSyncScheduler()
        scheduler._boot_at = timezone.now() - timedelta(hours=1)
        with patch.object(scheduler, '_run_sync') as run_sync:
            scheduler._maybe_run_sync()
        run_sync.assert_not_called()

    def test_auto_sync_skips_when_scheduled_sync_is_disabled(self):
        SystemSetting.objects.create(
            key='system_webdav_config',
            value={
                'enabled': True,
                'auto_sync_enabled': False,
                'protocol': 'webdav',
                'url': 'https://dav.example.com',
                'remote_path': '/o-doc-backup/',
            },
        )
        scheduler = WebDavAutoSyncScheduler()
        scheduler._boot_at = timezone.now() - timedelta(hours=1)
        with patch.object(scheduler, '_run_sync') as run_sync:
            scheduler._maybe_run_sync()
        run_sync.assert_not_called()

    def test_auto_sync_is_not_due_immediately_after_boot(self):
        scheduler = WebDavAutoSyncScheduler()
        scheduler._boot_at = timezone.now()
        self.assertFalse(scheduler._is_due({}, 30))
        self.assertFalse(scheduler._is_due({
            'last_success_at': (timezone.now() - timedelta(hours=2)).isoformat(),
        }, 30))

    def test_auto_sync_becomes_due_after_boot_grace(self):
        scheduler = WebDavAutoSyncScheduler()
        scheduler._boot_at = timezone.now() - timedelta(minutes=6)
        self.assertTrue(scheduler._is_due({}, 30))

    def test_cancel_running_sync_releases_lock(self):
        SystemSetting.objects.create(
            key='system_webdav_sync_runtime',
            value={
                'status': 'running',
                'runner_id': 'scheduler:host:1',
                'last_started_at': timezone.now().isoformat(),
            }
        )
        cancelled, runtime = cancel_running_sync()
        self.assertTrue(cancelled)
        self.assertEqual(runtime.get('status'), 'running')
        self.assertEqual(runtime.get('runner_id'), 'scheduler:host:1')
        self.assertTrue(runtime.get('cancel_requested'))
        self.assertEqual(runtime.get('last_error'), '')
        self.assertIn('同步已取消', runtime.get('last_summary'))

    def test_scheduler_pauses_immediately_on_non_retryable_version_error(self):
        admin = User.objects.create_superuser(username='sync_admin', email='admin@example.com', password='pass')
        for error in (
            NonRetryableSyncError('远端快照由过旧或不兼容的系统版本 v1.4.9 生成，无法直接合并或下载。'),
            SyncError('战斗快照版本过新，请升级所有设备'),
        ):
            with self.subTest(error=str(error)):
                SystemSetting.objects.filter(key='system_webdav_sync_runtime').delete()
                Notification.objects.all().delete()
                scheduler = WebDavAutoSyncScheduler()
                scheduler._boot_at = timezone.now() - timedelta(hours=1)
                manager = Mock()
                manager.sync_v2.side_effect = error
                with patch.object(scheduler, '_build_sync_manager', return_value=manager):
                    scheduler._run_sync({'interval': 30}, {})
                state = get_runtime_state()
                self.assertEqual(state['status'], 'error')
                self.assertTrue(state['auto_sync_paused'])
                self.assertEqual(state['auto_sync_consecutive_failures'], 1)
                self.assertEqual(state['auto_sync_next_retry_at'], '')
                self.assertTrue(state['auto_sync_pause_notice_sent'])
                self.assertFalse(scheduler._is_due(state, 30))
                notices = list(Notification.objects.filter(user=admin))
                self.assertEqual(len(notices), 1)
                self.assertEqual(notices[0].title, '自动同步已暂停，存在版本或格式不兼容')
                self.assertIn(str(error), notices[0].content)

        SystemSetting.objects.filter(key='system_webdav_sync_runtime').delete()
        Notification.objects.all().delete()
        scheduler = WebDavAutoSyncScheduler()
        scheduler._boot_at = timezone.now() - timedelta(hours=1)
        manager = Mock()
        manager.sync_v2.side_effect = SyncError('连接超时')
        with patch.object(scheduler, '_build_sync_manager', return_value=manager):
            scheduler._run_sync({'interval': 30}, {})
        transient_state = get_runtime_state()
        self.assertEqual(transient_state['status'], 'error')
        self.assertFalse(transient_state['auto_sync_paused'])
        self.assertEqual(transient_state['auto_sync_consecutive_failures'], 1)
        self.assertTrue(transient_state['auto_sync_next_retry_at'])
        self.assertFalse(transient_state.get('auto_sync_pause_notice_sent'))
        self.assertEqual(Notification.objects.count(), 0)

    def test_scheduler_reclaims_orphaned_same_device_lock_but_rejects_other_device(self):
        with tempfile.TemporaryDirectory(prefix='odoc-scheduler-lock-') as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                client = MemoryStorageClient()
                manager = SyncManager(client, '/backup')
                lock_dir = f'{manager.remote.v2_dir}/.sync-lock'
                client.ensure_directory(lock_dir)
                manager.remote.write_json({
                    'runner_id': 'scheduler:crashed:1:lease:dead',
                    'device_id': get_device_id(),
                    'started_at': timezone.now().isoformat(),
                }, f'{lock_dir}/lock.json')

                scheduler = WebDavAutoSyncScheduler()
                scheduler._boot_at = timezone.now() - timedelta(hours=1)
                with patch.object(scheduler, '_build_sync_manager', return_value=manager):
                    scheduler._run_sync({'interval': 30}, {})

                recovered = get_runtime_state()
                self.assertEqual(recovered['status'], 'success', recovered.get('last_error'))
                self.assertNotIn(lock_dir, client.directories)

                client.ensure_directory(lock_dir)
                manager.remote.write_json({
                    'runner_id': 'scheduler:peer:1:lease:live',
                    'device_id': 'other-device',
                    'started_at': timezone.now().isoformat(),
                }, f'{lock_dir}/lock.json')
                SystemSetting.objects.filter(key='system_webdav_sync_runtime').delete()

                scheduler2 = WebDavAutoSyncScheduler()
                scheduler2._boot_at = timezone.now() - timedelta(hours=1)
                with patch.object(scheduler2, '_build_sync_manager', return_value=manager):
                    scheduler2._run_sync({'interval': 30}, {})

                blocked = get_runtime_state()
                self.assertEqual(blocked['status'], 'error')
                self.assertIn('另一台设备正在同步', blocked['last_error'])
                self.assertIn(lock_dir, client.directories)

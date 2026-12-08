import hashlib
import json
import zipfile
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.test import TestCase
from PIL import Image
from rest_framework.test import APIRequestFactory, force_authenticate

from assets.compression_views import ResourceCompressionView
from assets.image_compression import compress_image
from assets.models import Asset
from assets.views import ResourceDownloadView, ResourceListView, ResourceUploadView
from prompts.article_illustration import save_article_illustration
from prompts.generation import _validate_image_content
from system_settings.sync_execution import acquire_execution, release_execution
from system_settings.models import SyncEntityState
from user.models import UserProfile
from utils.resource_assets import get_resource_view_url
from utils.sync_manager import SyncManager


def sample_png(mode='RGB'):
    buffer = BytesIO()
    color = (210, 30, 90, 112) if mode == 'RGBA' else (210, 30, 90)
    Image.new(mode, (640, 440), color).save(buffer, 'PNG', compress_level=0)
    return buffer.getvalue()


class ImageCompressionTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.media = Path(directory.name)
        self.enterContext(self.settings(MEDIA_ROOT=self.media))
        self.factory = APIRequestFactory()
        self.user = SimpleNamespace(is_authenticated=True, profile=SimpleNamespace(userid='admin'))
        self.original = sample_png()

    def make_asset(self):
        path = self.media / 'image/original.png'
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(self.original)
        return Asset.objects.create(
            id='image-test', name='original.png', original_name='original.png', uploader='admin',
            file_type='image', file_extension='.png', mime_type='image/png',
            file_path='image/original.png', file_size=len(self.original),
            file_hash=hashlib.md5(self.original).hexdigest(), metadata={'other': True},
        )

    def request_compression(self, resource_id, user=None):
        request = self.factory.post(f'/api/resource/compress/{resource_id}')
        force_authenticate(request, self.user if user is None else user)
        return ResourceCompressionView.as_view()(request, resource_id)

    def test_manual_compression_replaces_bytes_and_syncs_metadata_without_changing_url(self):
        asset = self.make_asset()
        path = get_resource_view_url(asset.pk)
        original_etag = f'"{asset.file_hash}"'
        asset.name = '照' * 251 + '.png'
        asset.save(update_fields=['name'])
        initial_revision = SyncEntityState.objects.get(model_label="assets.asset", object_pk=asset.pk).revision_at
        with self.captureOnCommitCallbacks(execute=True):
            response = self.request_compression(asset.pk)
        self.assertEqual(response.data['data']['status'], 'compressed')
        asset.refresh_from_db()
        self.assertEqual(get_resource_view_url(asset.pk), path)
        self.assertEqual(len(asset.name), 255)
        self.assertEqual(asset.metadata['image_compression']['original_size'], len(self.original))
        self.assertTrue(asset.metadata['other'])
        self.assertNotEqual(SyncEntityState.objects.get(model_label="assets.asset", object_pk=asset.pk).revision_at, initial_revision)
        self.assertFalse((self.media / 'image/original.png').exists())
        request = self.factory.get(path, HTTP_IF_NONE_MATCH=original_etag)
        force_authenticate(request, self.user)
        download = ResourceDownloadView.as_view()(request, asset.pk)
        self.assertEqual(download['Content-Type'], 'image/webp')
        self.assertEqual(hashlib.md5(b''.join(download.streaming_content)).hexdigest(), asset.file_hash)
        cached = self.factory.get(path, HTTP_IF_NONE_MATCH=download['ETag'])
        download.file_to_stream.close()
        force_authenticate(cached, self.user)
        self.assertEqual(ResourceDownloadView.as_view()(cached, asset.pk).status_code, 304)
        request = self.factory.get('/api/resource/list')
        force_authenticate(request, self.user)
        row = ResourceListView.as_view()(request).data['data']['list'][0]
        self.assertFalse(row['canCompress'])
        self.assertEqual(row['compression']['originalSize'], len(self.original))
        self.assertEqual(self.request_compression(asset.pk).data['data']['status'], 'already_compressed')
        backup = self.media / 'verify.zip'
        SyncManager().write_local_backup_zip(backup)
        with zipfile.ZipFile(backup) as archive:
            rows = json.loads(archive.read('data_index.json'))
            resource = next(row for row in rows if row['model'] == 'assets.asset' and row['pk'] == asset.pk)
            self.assertEqual(resource['fields']['metadata']['image_compression'], asset.metadata['image_compression'])
            self.assertNotIn('media/image/original.png', archive.namelist())
            self.assertEqual(hashlib.md5(archive.read(f'media/{asset.file_path}')).hexdigest(), asset.file_hash)

    def test_a_shared_file_is_kept_for_the_other_resource(self):
        asset = self.make_asset()
        other = Asset.objects.create(
            id='other-test', name='shared.png', original_name='shared.png', uploader='admin',
            file_type='image', file_extension='.png', mime_type='image/png',
            file_path=asset.file_path, file_size=asset.file_size, file_hash=asset.file_hash,
        )
        with self.captureOnCommitCallbacks(execute=True):
            response = self.request_compression(asset.pk)
        self.assertEqual(response.data['data']['status'], 'compressed')
        self.assertEqual((self.media / other.file_path).read_bytes(), self.original)

    def test_private_legacy_path_stays_closed_when_original_cleanup_fails(self):
        for source in ('diary', 'quant'):
            with self.subTest(source=source):
                asset = self.make_asset()
                asset.source_type = source
                asset.save(update_fields=['source_type'])
                old_path = self.media / asset.file_path
                url = f'/media/{asset.file_path}'
                self.assertEqual(self.client.get(url).status_code, 404)
                with patch('assets.resource_compression.delete_asset_physical_file') as cleanup:
                    with self.captureOnCommitCallbacks(execute=True):
                        response = self.request_compression(asset.pk)
                    cleanup.assert_called_once()
                self.assertEqual(response.data['data']['status'], 'compressed')
                self.assertTrue(old_path.exists())
                self.assertEqual(self.client.get(url).status_code, 404)
                asset.delete()
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_public_legacy_path_serves_replacement_and_unregistered_output_is_closed(self):
        asset = self.make_asset()
        url = f'/media/{asset.file_path}'
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.request_compression(asset.pk).data['data']['status'], 'compressed')
        asset.refresh_from_db()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/webp')
        self.assertEqual(b''.join(response.streaming_content), (self.media / asset.file_path).read_bytes())
        asset.delete()
        self.assertEqual(self.client.get(f'/media/{asset.file_path}').status_code, 404)

    def test_registered_account_avatar_keeps_its_legacy_url(self):
        owner = get_user_model().objects.create_user(username='avatar-owner')
        avatar = self.media / 'avatars/user_avatar.png'
        avatar.parent.mkdir()
        avatar.write_bytes(self.original)
        url = '/media/avatars/user_avatar.png'
        UserProfile.objects.update_or_create(user=owner, defaults={'avatar': url})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), self.original)

    def test_sync_lock_and_ownership_prevent_replacement(self):
        asset = self.make_asset()
        other_user = SimpleNamespace(is_authenticated=True, profile=SimpleNamespace(userid='other'))
        self.assertEqual(self.request_compression(asset.pk, other_user).status_code, 404)
        self.assertTrue(acquire_execution('test-sync'))
        try:
            self.assertEqual(self.request_compression(asset.pk).status_code, 409)
        finally:
            release_execution('test-sync')
        self.assertTrue((self.media / asset.file_path).exists())

    def test_generated_and_agent_uploaded_images_use_shared_codec(self):
        image = _validate_image_content(self.original)
        saved = save_article_illustration(image=image, user_id='admin', task_id='agent-image', compress=True)
        asset = Asset.objects.get(pk=saved['id'])
        self.assertEqual(asset.mime_type, 'image/webp')
        self.assertEqual(asset.metadata['image_compression']['mode'], 'quality92')
        request = self.factory.post('/api/resource/upload', {
            'file': SimpleUploadedFile('portrait.png', sample_png('RGBA'), content_type='image/png'),
            'source_type': 'agent_art',
        })
        force_authenticate(request, self.user)
        uploaded = ResourceUploadView.as_view()(request)
        portrait = Asset.objects.get(pk=uploaded.data['data']['id'])
        self.assertEqual(portrait.metadata['image_compression']['mode'], 'lossless')

    def test_transparency_is_pixel_exact_and_webp_is_not_reencoded(self):
        original = sample_png('RGBA')
        encoded = compress_image(original)
        self.assertTrue(encoded.lossless)
        with Image.open(BytesIO(original)) as source, Image.open(BytesIO(encoded.content)) as result:
            self.assertEqual(source.tobytes(), result.convert('RGBA').tobytes())
        self.assertIsNone(compress_image(encoded.content))

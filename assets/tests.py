import os
import shutil
import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIRequestFactory

from anthology.models import Anthology, Book
from assets.models import Asset
from assets.views import ResourceDownloadView, ResourceListView
from article.models import Article, ArticleAsset
from utils.error_codes import ErrorCode


TEST_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ResourceAvailabilityTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.factory = APIRequestFactory()
        self.anthology = Anthology.objects.create(
            coll_id='coll_resource_book_test', title='书架测试', type='book', user_id='admin')
        self.asset = Asset.objects.create(
            id='missing_book_asset', name='missing.txt', original_name='missing.txt',
            file_type='document', file_size=10, file_path='books/missing.txt',
            file_extension='.txt', mime_type='text/plain', uploader='admin',
            file_hash='missing-book-asset', metadata={'book': True})
        self.book = Book.objects.create(
            book_id='book_resource_test', anthology=self.anthology, asset=self.asset,
            title='缺失正文的书', book_format='txt', local_state='cloud_only')

    def _create_cover_asset(self):
        return Asset.objects.create(
            id='book_cover_asset', name='cover.jpg', original_name='cover.jpg',
            file_type='image', file_size=10, file_path='book_covers/cover.jpg',
            file_extension='.jpg', mime_type='image/jpeg', uploader='admin',
            file_hash='book-cover-asset', metadata={'book_cover': True})

    def test_list_marks_missing_book_file_and_keeps_book_reference_linked(self):
        request = self.factory.get('/api/resource/list', {'type': 'document'})
        response = ResourceListView.as_view()(request)

        resource = response.data['data']['list'][0]
        self.assertFalse(resource['fileExists'])
        self.assertTrue(resource['linked'])
        self.assertEqual(resource['sourceBook']['id'], self.book.book_id)
        self.assertEqual(resource['sourceBook']['title'], self.book.title)

        unlinked_request = self.factory.get('/api/resource/list', {'linked': 'false'})
        unlinked_response = ResourceListView.as_view()(unlinked_request)
        self.assertEqual(unlinked_response.data['data']['total'], 0)

        missing_request = self.factory.get('/api/resource/list', {'missing': 'true'})
        missing_response = ResourceListView.as_view()(missing_request)
        self.assertEqual(missing_response.data['data']['total'], 1)

    def test_download_missing_file_returns_http_not_found(self):
        request = self.factory.get(f'/api/resource/download/{self.asset.id}')
        response = ResourceDownloadView.as_view()(request, self.asset.id)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], ErrorCode.RESOURCE_NOT_FOUND.code)

    def test_list_marks_book_cover_as_linked(self):
        cover_asset = self._create_cover_asset()
        self.book.cover_asset = cover_asset
        self.book.save(update_fields=['cover_asset'])
        os.makedirs(os.path.join(TEST_MEDIA_ROOT, 'book_covers'), exist_ok=True)
        with open(os.path.join(TEST_MEDIA_ROOT, cover_asset.file_path), 'wb') as output:
            output.write(b'cover-bytes')

        request = self.factory.get('/api/resource/list', {'type': 'image'})
        with CaptureQueriesContext(connection) as queries:
            response = ResourceListView.as_view()(request)

        resource = response.data['data']['list'][0]
        self.assertTrue(resource['linked'])
        self.assertEqual(resource['sourceBook']['role'], 'cover')
        self.assertEqual(resource['sourceBook']['title'], self.book.title)
        book_query = next(query['sql'] for query in queries.captured_queries
                          if 'FROM "books"' in query['sql'] and '"cover_asset_id" IN' in query['sql'])
        self.assertNotIn('"books"."metadata"', book_query)

        download_request = self.factory.get(f'/api/resource/view/{cover_asset.id}')
        download_response = ResourceDownloadView.as_view()(download_request, cover_asset.id)
        self.assertEqual(download_response.status_code, 200)

    def test_plain_list_scopes_quant_references_to_current_page(self):
        from utils.resource_assets import get_quant_resource_usage
        with patch('assets.views.get_quant_resource_usage', wraps=get_quant_resource_usage) as usage:
            response = ResourceListView.as_view()(self.factory.get('/api/resource/list'))
        self.assertEqual(response.status_code, 200)
        usage.assert_called_once_with({self.asset.id}, owner='admin')

    def test_list_loads_linked_articles_with_page_and_preserves_source(self):
        for number in range(3):
            article = Article.objects.create(
                article_id=f'asset_article_{number}', title=f'文章 {number}',
                coll_id=self.anthology.pk, author='admin', content='正文',
            )
            Asset.objects.create(
                id=f'linked_asset_{number}', name=f'{number}.jpg', original_name=f'{number}.jpg',
                file_type='image', file_size=10, file_path=f'image/{number}.jpg',
                file_extension='.jpg', mime_type='image/jpeg', uploader='admin',
                file_hash=f'linked-hash-{number}', linked_article=article, is_linked=True,
            )

        with CaptureQueriesContext(connection) as queries:
            response = ResourceListView.as_view()(self.factory.get('/api/resource/list', {'type': 'image'}))

        self.assertEqual(response.status_code, 200)
        rows = response.data['data']['list']
        self.assertEqual(
            {(row['sourceArticle']['id'], row['sourceArticle']['title'], row['sourceArticle']['collId'])
             for row in rows},
            {(f'asset_article_{number}', f'文章 {number}', self.anthology.pk) for number in range(3)},
        )
        self.assertEqual(response.data['data']['totalSize'], 30)
        self.assertEqual(response.data['data']['typeSizes'], {'image': {'size': 30, 'unit': 'B'}})
        self.assertEqual(response.data['data']['formattedTotalSize'], {'size': 30, 'unit': 'B'})
        article_fetches = [
            query['sql'] for query in queries.captured_queries
            if 'FROM "articles" WHERE "articles"."article_id" =' in query['sql']
        ]
        self.assertEqual(article_fetches, [])
        prefetched_articles = [
            query['sql'] for query in queries.captured_queries
            if 'SELECT "articles"."article_id", "articles"."title", "articles"."coll_id" FROM "articles"' in query['sql']
        ]
        self.assertEqual(len(prefetched_articles), 1)
        self.assertNotIn('"articles"."content"', prefetched_articles[0])
        self.assertFalse(any('"articles"."content"' in query['sql'] for query in queries.captured_queries))

    def test_list_size_totals_respect_filters_and_empty_results(self):
        self._create_cover_asset()
        for params, total, types in (
            ({}, 20, {'document': {'size': 10, 'unit': 'B'}, 'image': {'size': 10, 'unit': 'B'}}),
            ({'type': 'document'}, 10, {'document': {'size': 10, 'unit': 'B'}}),
            ({'type': 'audio'}, 0, {}),
        ):
            with self.subTest(params=params):
                result = ResourceListView.as_view()(self.factory.get('/api/resource/list', params)).data['data']
                self.assertEqual(result['totalSize'], total)
                self.assertEqual(result['formattedTotalSize'], {'size': total, 'unit': 'B'})
                self.assertEqual(result['typeSizes'], types)

    def test_article_usage_keeps_content_priority_and_structured_fallback(self):
        from utils.resource_assets import get_article_resource_usage

        structured = Article.objects.create(
            article_id='structured', title='结构化引用', coll_id=self.anthology.pk,
            author='admin', content='无图片',
        )
        ArticleAsset.objects.create(article=structured, asset=self.asset, role='material')
        text = Article.objects.create(
            article_id='text-source', title='正文引用', coll_id=self.anthology.pk,
            author='admin', content=f'![图片](/api/resource/view/{self.asset.pk})',
        )
        self.assertEqual(get_article_resource_usage()[self.asset.pk], {
            'id': text.pk, 'title': text.title, 'collId': text.coll_id,
        })
        text.is_valid = False
        text.save(update_fields=['is_valid'])
        self.assertEqual(get_article_resource_usage([self.asset.pk])[self.asset.pk], {
            'id': structured.pk, 'title': structured.title, 'collId': structured.coll_id,
        })

    def test_list_sorts_by_file_size_before_pagination(self):
        cover = self._create_cover_asset()
        self.asset.file_size = 1024
        self.asset.save(update_fields=['file_size'])

        for sort, expected_ids in (
            ('-size', (self.asset.id, cover.id)),
            ('size', (cover.id, self.asset.id)),
            ('unsupported', (cover.id, self.asset.id)),
        ):
            for page, expected_id in enumerate(expected_ids, start=1):
                with self.subTest(sort=sort, page=page):
                    request = self.factory.get('/api/resource/list', {
                        'sort': sort, 'page': page, 'page_size': 1,
                    })
                    response = ResourceListView.as_view()(request)
                    self.assertEqual(response.status_code, 200)
                    data = response.data['data']
                    self.assertEqual(data['total'], 2)
                    self.assertEqual([row['id'] for row in data['list']], [expected_id])

    def test_owned_asset_does_not_scan_moments(self):
        from types import SimpleNamespace
        from assets.views import can_read_asset
        request = SimpleNamespace(user=SimpleNamespace(is_authenticated=True))
        with patch('assets.views.get_current_user_identifier', return_value='admin'), patch(
            'system_settings.agent_world.social_models.Moment.objects.filter'
        ) as moments:
            self.assertTrue(can_read_asset(request, self.asset))
        moments.assert_not_called()

from unittest.mock import patch
from django.contrib.auth.models import User
from tempfile import TemporaryDirectory
from pathlib import Path
from django.conf import settings
from django.test import TestCase
from rest_framework.test import APIClient
from requests import Timeout

from article.models import Image
from utils.sync_manager import SyncManager
from .models import GeoLocation, GeoBinding, SyncEntityState, SystemSetting
from .photo_geonames import KEY, _cache


class CityTests(TestCase):
    base = '/api/settings/locations/'
    config = {'username': 'fixture', 'enabled': True, 'autoGps': True}
    city = dict(country='土耳其', city='伊斯坦布尔', latitude='41.010000', longitude='28.958000')
    candidate = dict(geonameId=745044, countryCode='TR', country='土耳其', geonameName='伊斯坦堡',
                     originalName='Istanbul', adminName='伊斯坦布尔', latitude='41.013840', longitude='28.949660')

    def setUp(self):
        _cache.clear()
        self.addCleanup(_cache.clear)
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user('camera', is_superuser=True))

    def post(self, path, **payload):
        return self.client.post(self.base + path, payload, format='json')

    def enable(self):
        response = self.client.put(self.base + 'service/', self.config, format='json')
        self.assertEqual(response.json()['data'], self.config)

    @patch('system_settings.photo_geonames.requests.get')
    def test_query(self, get):
        self.assertEqual(APIClient().get(self.base + 'service/').status_code, 401)
        coords = dict(latitude=41.01, longitude=28.958, automatic=True)
        self.assertEqual(self.post('lookup/', **coords).status_code, 400)
        self.enable()
        self.assertEqual(self.post('lookup/', latitude=91, longitude=1).status_code, 400)
        get.assert_not_called()
        get.return_value.json.return_value = {'geonames': [dict(
            geonameId=745044, name='伊斯坦堡', countryName='土耳其', countryCode='TR',
            lat='41.01384', lng='28.94966', toponymName='Istanbul', adminName1='伊斯坦布尔')]}
        for _ in range(2):
            self.assertEqual(self.post('lookup/', **coords).json()['data'], [self.candidate])
        get.assert_called_once()
        self.assertEqual(get.call_args.kwargs['params']['cities'], 'cities15000')
        self.assertEqual(self.post('lookup/', query='伊斯坦布尔').json()['data'], [self.candidate])
        self.assertEqual(get.call_args.kwargs['params']['featureClass'], 'P')
        get.return_value.json.return_value = {'status': {'value': 18}}
        self.assertEqual(self.post('probe/', username='fixture').status_code, 429)
        get.side_effect = Timeout
        self.assertEqual(self.post('lookup/', query='大阪').status_code, 503)
        self.assertFalse(GeoLocation.objects.exists())

    def test_reuse_merge_and_history(self):
        old = self.post('', **self.city).json()['data']
        image = Image.objects.create(title='历史', image_url='fixture', location_id=old['id'], place_name='蓝色清真寺')
        first = self.post('bind/', candidate=self.candidate, targetId=old['id']).json()['data']
        self.assertEqual(first['photoCount'], 1)
        self.assertEqual(first['city'], self.city['city'])
        self.assertEqual(first['latitude'], self.city['latitude'])
        self.assertEqual(self.post('bind/', candidate=self.candidate).json()['data'], first)
        self.assertEqual(self.client.delete(self.base + old['id'] + '/').status_code, 409)
        other = self.post('bind/', candidate={**self.candidate, 'geonameId': 91}).json()['data']
        self.assertEqual(self.post('bind/', candidate=self.candidate, targetId=other['id']).status_code, 400)
        result = self.post(old['id'] + '/merge/', targetId=other['id']).json()['data']
        self.assertEqual(len(result['bindings']), 2)
        self.assertEqual(result['photoCount'], 1)
        self.assertTrue(SyncEntityState.objects.get(model_label='system_settings.geolocation', object_pk=old['id']).is_deleted)
        self.client.put(self.base + other['id'] + '/', self.city, format='json')
        image.refresh_from_db()
        self.assertEqual((image.location_id, image.city, image.place_name), (other['id'], self.city['city'], '蓝色清真寺'))
        self.assertEqual(len(self.post(other['id'] + '/unbind/', geonameId=91).json()['data']['bindings']), 1)

    def test_conflict_and_invalid_payload_preserve_existing_city(self):
        first = self.post('bind/', candidate=self.candidate).json()['data']
        other = {**self.candidate, 'geonameId': 88}
        self.assertEqual(self.post('bind/', candidate=other).status_code, 409)
        self.assertEqual(self.post('bind/', candidate=other, city='伊斯坦堡（同名）').status_code, 200)
        self.assertEqual(self.post('bind/', candidate={**other, 'geonameId': 99, 'countryCode': 'JP'},
                                   targetId=first['id']).status_code, 400)
        self.assertEqual(self.post(first['id'] + '/merge/', targetId=first['id']).status_code, 400)
        self.assertEqual(self.post(first['id'] + '/merge/').status_code, 400)
        self.assertEqual(self.post(first['id'] + '/unbind/').status_code, 400)
        self.assertEqual(self.post('', **{**self.city, 'latitude': ''}).status_code, 400)
        self.assertEqual(GeoBinding.objects.count(), 2)
        self.assertEqual(GeoLocation.objects.count(), 2)

    def test_unbound_id_can_be_reassigned_without_overwriting_old_city(self):
        old = self.post('bind/', candidate=self.candidate, city='旧城').json()['data']
        self.post(old['id'] + '/unbind/', geonameId=self.candidate['geonameId'])
        new = self.post('bind/', candidate=self.candidate).json()['data']
        self.assertNotEqual(new['id'], old['id'])
        self.assertEqual(GeoLocation.objects.get(pk=old['id']).city, '旧城')
        self.assertEqual(GeoBinding.objects.get().location_id, new['id'])

    def test_sync_roundtrip(self):
        self.enable()
        city = self.post('bind/', candidate=self.candidate).json()['data']
        self.post('bind/', candidate={**self.candidate, 'geonameId': 92}, targetId=city['id'])
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(self.settings(MEDIA_ROOT=root / 'media'))
        self.assertTrue(Path(settings.MEDIA_ROOT).resolve().is_relative_to(root))
        Image.objects.create(title='日落', image_url='fixture', location_id=city['id'])
        manager = SyncManager()
        rows = manager.build_snapshot_data()
        self.assertEqual(len([r for r in rows if r['model'] == 'system_settings.geobinding']), 2)
        self.assertTrue(SyncEntityState.objects.filter(model_label='system_settings.geobinding', object_pk='92').exists())
        Image.objects.all().delete()
        GeoLocation.objects.all().delete()
        SystemSetting.objects.filter(pk=KEY).delete()
        for _ in range(2):
            manager.apply_snapshot_data(rows, full_overwrite=True)
            rows = manager.build_snapshot_data()
        self.assertEqual(self.client.get(self.base + 'service/').json()['data'], self.config)
        self.assertEqual(Image.objects.get().location.bindings.count(), 2)

    def test_stale_photo_projection_and_failed_merge_rollback(self):
        from article.serializers import ImageSerializer
        from .photo_cities import merge

        source = GeoLocation.objects.create(**self.city)
        dest = GeoLocation.objects.create(**{**self.city, 'city': '另一个城市'})
        image = Image.objects.create(title='老照片', image_url='fixture', location=source)
        Image.objects.filter(pk=image.pk).update(city='旧名称', latitude=None)
        image.refresh_from_db()
        data = ImageSerializer(image).data
        self.assertEqual(data['city'], source.city)
        self.assertEqual(data['latitude'], self.city['latitude'])
        with patch.object(GeoLocation, 'delete', side_effect=RuntimeError('rollback')):
            with self.assertRaises(RuntimeError):
                merge(source.pk, dest.pk)
        image.refresh_from_db()
        self.assertEqual(image.location_id, source.pk)
        self.assertTrue(GeoLocation.objects.filter(pk=source.pk).exists())

    @patch('system_settings.photo_geonames.requests.get')
    def test_manual_only_and_bad_provider_response(self, get):
        self.assertEqual(self.client.put(self.base + 'service/', {**self.config, 'username': ''}, format='json').status_code, 400)
        self.client.put(self.base + 'service/', {**self.config, 'autoGps': False}, format='json')
        self.assertEqual(self.post('lookup/', latitude=1, longitude=2, automatic=True).status_code, 400)
        get.assert_not_called()
        get.return_value.json.return_value = {'geonames': [{'name': '缺少经纬度'}]}
        self.assertEqual(self.post('lookup/', query='上海').status_code, 503)
        get.return_value.json.return_value = {'geonames': []}
        self.assertEqual(self.post('lookup/', query='上海').json()['data'], [])

    @patch('system_settings.photo_geonames.requests.get')
    def test_shared_library_member_can_only_add_verified_standard_city(self, get):
        self.enable()
        old = self.post('', **self.city).json()['data']
        image = Image.objects.create(title='私人照片', image_url='fixture', location_id=old['id'])
        member = APIClient()
        member.force_authenticate(User.objects.create_user('member', is_staff=True))
        base = self.base
        detail = base + old['id'] + '/'
        self.assertEqual(member.get(base).json()['data'][0]['id'], old['id'])
        self.assertEqual(member.get(base + 'service/').json()['data']['username'], '')
        for method, url in [('post', base), ('put', detail), ('patch', detail), ('delete', detail),
                            ('post', detail + 'merge/'), ('post', detail + 'unbind/'),
                            ('post', base + 'probe/'), ('put', base + 'service/')]:
            self.assertEqual(getattr(member, method)(url, {}, format='json').status_code, 403)
        get.return_value.json.return_value = {'geonames': [dict(
            geonameId=1853909, name='大阪', countryName='日本', countryCode='JP',
            lat='34.69', lng='135.50', toponymName='Osaka', adminName1='大阪府')]}
        item = member.post(base + 'lookup/', {'query': '大阪'}, format='json').json()['data'][0]

        def submit(candidate, **extra):
            return member.post(base + 'bind/', {'candidate': candidate, **extra}, format='json')

        self.assertEqual(submit(self.candidate).status_code, 403)
        self.assertEqual(submit(item, targetId=old['id']).status_code, 403)
        self.assertEqual(submit(item, city='任意名称').status_code, 403)
        for key, value in [('latitude', '38.000000'), ('geonameName', '任意名称'), ('geonameId', 42)]:
            self.assertEqual(submit({**item, key: value}).status_code, 403)
        self.assertEqual(submit(item).json()['data']['city'], '大阪')
        self.assertEqual(submit(item).json()['data']['city'], '大阪')
        self.assertEqual(len(self.client.get(base).json()['data']), 2)
        member.force_authenticate(User.objects.create_user('second'))
        self.assertEqual(submit(item).status_code, 403)
        image.refresh_from_db()
        self.assertEqual(image.location_id, old['id'])

    def test_unbound_country_guard_and_alias(self):
        old = self.post('', **{**self.city, 'country': '中国'}).json()['data']
        self.assertEqual(self.post('bind/', candidate=self.candidate, targetId=old['id']).status_code, 400)
        other = self.post('', **{**self.city, 'country': 'Turkey'}).json()['data']
        self.assertEqual(self.post('bind/', candidate=self.candidate, targetId=other['id']).status_code, 200)
        path = self.base + other['id'] + '/'
        self.assertEqual(self.client.patch(path, {'country': '日本'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(path, {'country': '土耳其'}, format='json').status_code, 200)

    def test_deleted_photo_detaches_with_sync_revision(self):
        city = self.post('bind/', candidate=self.candidate).json()['data']
        photo = Image.objects.create(title='历史', image_url='fixture', location_id=city['id'], is_valid=False)
        revision = SyncEntityState.objects.get(model_label='article.image', object_pk=photo.pk)
        before = revision.revision_at
        self.assertEqual(self.client.get(self.base).json()['data'][0]['photoCount'], 0)
        self.assertEqual(self.client.delete(self.base + city['id'] + '/').status_code, 200)
        revision.refresh_from_db()
        self.assertGreater(revision.revision_at, before)
        photo.refresh_from_db()
        self.assertIsNone(photo.location_id)
        self.assertEqual(photo.city, city['city'])
        self.assertFalse(GeoBinding.objects.exists())

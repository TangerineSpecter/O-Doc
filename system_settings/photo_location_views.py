from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated, BasePermission
from rest_framework.exceptions import PermissionDenied

from utils.response_utils import success_result, valid_result
from . import photo_cities as cities, photo_geonames as geo
from .models import GeoBinding, GeoLocation, SystemSetting
from .serializers import GeoLocationSerializer


class SharedLibraryPermission(BasePermission):
    message = '仅管理员可维护全局拍摄地点库和服务配置'

    def has_permission(self, request, view):
        return (request.user.is_superuser or request.method in ('GET', 'HEAD', 'OPTIONS')
                or view.action in ('lookup', 'bind'))


class ProbeRequest(serializers.Serializer):
    username = serializers.RegexField(r'^[a-zA-Z0-9_.-]+$', max_length=100)


class UnbindRequest(serializers.Serializer):
    geoname_id = serializers.IntegerField(min_value=1, max_value=9007199254740991)


class MergeRequest(serializers.Serializer):
    target_id = serializers.CharField(max_length=40)


class BindRequest(serializers.Serializer):
    candidate = geo.Candidate()
    target_id = serializers.CharField(max_length=40, required=False, allow_blank=True)
    city = serializers.CharField(max_length=100, required=False, allow_blank=True)


class GeoLocationViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, SharedLibraryPermission]
    queryset = GeoLocation.objects.prefetch_related('bindings').annotate(
        photo_count=Count('images', filter=Q(images__is_valid=True)))
    serializer_class = GeoLocationSerializer

    def get_queryset(self):
        if self.request.user.is_superuser:
            return super().get_queryset()
        # 共享城市不公开其他用户的照片数量。
        return GeoLocation.objects.prefetch_related('bindings')

    def handle_exception(self, exc):
        if isinstance(exc, PermissionDenied):
            return valid_result(str(exc.detail), status=403)
        if isinstance(exc, geo.ServiceError):
            return valid_result(str(exc), status=exc.status)
        if isinstance(exc, serializers.ValidationError):
            detail = exc.detail
            while isinstance(detail, (list, dict)) and detail:
                detail = next(iter(detail.values())) if isinstance(detail, dict) else detail[0]
            return valid_result(str(detail), status=400)
        if isinstance(exc, IntegrityError):
            return valid_result('城市名称或绑定重复，请刷新后选择已有城市或修改显示名', status=409)
        return super().handle_exception(exc)

    def list(self, request):
        return success_result(self.get_serializer(self.get_queryset(), many=True).data)

    def _result(self, pk):
        return success_result(self.get_serializer(self.get_queryset().get(pk=pk)).data)

    @transaction.atomic
    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._result(serializer.save().pk)

    @transaction.atomic
    def update(self, request, pk=None, **kwargs):
        serializer = self.get_serializer(cities.locked(pk), data=request.data, partial=kwargs.get('partial', False))
        serializer.is_valid(raise_exception=True)
        city = serializer.instance
        name = serializer.validated_data.get('country', city.country)
        if name != city.country and city.bindings.exists() and not cities.same_country(city.country, name):
            return valid_result('已绑定城市不能更换国家，请先解除绑定', status=400)
        city = serializer.save()
        cities.refresh_photos(city, city)
        return self._result(pk)

    @transaction.atomic
    def destroy(self, request, pk=None):
        city = cities.locked(pk)
        if city.images.filter(is_valid=True).exists():
            return valid_result('仍有照片关联，请先归并或更换地点', status=409)
        cities.detach_deleted(city)
        city.delete()
        return success_result()

    @action(detail=False, methods=['get', 'put'])
    def service(self, request):
        if request.method == 'PUT':
            data = geo.Config(data=request.data)
            data.is_valid(raise_exception=True)
            SystemSetting.objects.update_or_create(key=geo.KEY, defaults={'value': data.validated_data})
        config = geo.config()
        if not request.user.is_superuser:
            config = {**config, 'username': ''}
        return success_result(config)

    @action(detail=False, methods=['post'])
    def probe(self, request):
        data = ProbeRequest(data=request.data)
        data.is_valid(raise_exception=True)
        geo.lookup(data.validated_data['username'], query='Osaka', probe=True)
        return success_result()

    @action(detail=False, methods=['post'])
    def lookup(self, request):
        data = geo.Query(data=request.data)
        data.is_valid(raise_exception=True)
        config = geo.config()
        if not config['enabled'] or not config['username'] or (
                data.validated_data['automatic'] and not config['auto_gps']):
            return valid_result('请先启用对应的 GeoNames 服务', status=400)
        results = geo.lookup(config['username'], **data.validated_data)
        if not request.user.is_superuser:
            results = [{**item, 'proof': signing.dumps(item, salt=f'photo-city:{request.user.pk}')}
                       for item in results]
        return success_result(results)

    @action(detail=False, methods=['post'])
    def bind(self, request):
        data = BindRequest(data=request.data)
        data.is_valid(raise_exception=True)
        if not request.user.is_superuser:
            if data.validated_data.get('target_id') or data.validated_data.get('city'):
                raise PermissionDenied('仅管理员可绑定已有城市或自定义名称')
            proof = request.data['candidate'].get('proof')
            if not isinstance(proof, str) or not geo.config()['enabled']:
                raise PermissionDenied('请重新在线查询城市')
            try:
                original = signing.loads(proof, salt=f'photo-city:{request.user.pk}', max_age=900)
            except signing.BadSignature:
                raise PermissionDenied('查询结果已失效，请重新查询') from None
            if original != geo.Candidate(data.validated_data['candidate']).data:
                raise PermissionDenied('只能录入 GeoNames 返回的标准城市')
        try:
            city = cities.bind(**data.validated_data)
        except IntegrityError:
            # 同一 ID 并发首次入库，失败的事务已回滚，复用胜出的城市。
            binding = GeoBinding.objects.filter(pk=data.validated_data['candidate']['geoname_id']).first()
            if not binding or (data.validated_data.get('target_id') or binding.location_id) != binding.location_id:
                raise
            return self._result(binding.location_id)
        return self._result(city.pk)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def unbind(self, request, pk=None):
        data = UnbindRequest(data=request.data)
        data.is_valid(raise_exception=True)
        gid = data.validated_data['geoname_id']
        cities.locked(pk).bindings.filter(pk=gid).delete()
        return self._result(pk)

    @action(detail=True, methods=['post'])
    def merge(self, request, pk=None):
        data = MergeRequest(data=request.data)
        data.is_valid(raise_exception=True)
        target = data.validated_data['target_id']
        return self._result(cities.merge(pk, target).pk)

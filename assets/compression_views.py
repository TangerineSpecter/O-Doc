import logging

from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from utils.response_utils import ErrorCode, error_result, success_result, valid_result
from system_settings.sync_execution import hold_media_replacement
from utils.drf_utils import get_current_user_identifier

from .models import Asset
from .resource_compression import compress_resource

logger = logging.getLogger(__name__)


class ResourceCompressionView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, resource_id):
        try:
            with hold_media_replacement() as allowed:
                if not allowed:
                    return valid_result('正在同步或导出备份，请稍后压缩', status=409)
                return success_result(compress_resource(resource_id, get_current_user_identifier(request)))
        except Asset.DoesNotExist:
            return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)
        except (OSError, ValueError):
            logger.exception('Failed to compress resource: resource_id=%s', resource_id)
            return error_result(ErrorCode.SYSTEM_ERROR, status=500)

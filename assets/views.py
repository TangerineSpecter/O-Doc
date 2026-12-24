import json
import logging
import mimetypes
import os

from django.conf import settings
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch, Q, Sum
from django.http import FileResponse, HttpResponse
from django.utils.cache import get_conditional_response
from django.utils.http import quote_etag
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from article.models import Article
from article.access import get_visible_article_queryset
from anthology.models import Anthology, Book
from utils.error_codes import ErrorCode
from utils.drf_utils import get_current_user_identifier
from utils.resource_assets import (
    delete_asset_record_and_file,
    extract_resource_ids_from_content,
    get_agent_resource_usage,
    get_article_resource_usage,
    get_image_resource_usage,
    get_prompt_resource_usage,
    get_quant_resource_usage,
    get_diary_resource_usage,
    is_asset_used_by_diary,
    is_asset_used_by_agent,
    is_asset_used_by_visible_author,
    is_asset_used_by_article,
    is_asset_used_by_image,
    is_asset_used_by_prompt,
    is_asset_used_by_quant,
)
from utils.response_utils import success_result, error_result, valid_result
from .models import Asset
from .serializers import AssetSerializer
from .image_compression import (
    COMPRESSION_KEY,
    MAX_IMAGE_BYTES,
    SUPPORTED_IMAGE_EXTENSIONS,
    compress_image,
    compression_status,
    webp_filename,
)
from .resource_compression import can_compress_asset


logger = logging.getLogger(__name__)


def get_visible_anthology_ids(request):
    queryset = Anthology.objects.filter(is_valid=True).exclude(type__in=['quant', 'backtest'])
    if request.user and request.user.is_authenticated:
        current_user_id = get_current_user_identifier(request)
        queryset = queryset.filter(Q(permission='public') | Q(user_id=current_user_id))
    else:
        queryset = queryset.filter(permission='public')
    return queryset.values_list('coll_id', flat=True)


def can_read_asset_via_article(request, asset, visible_articles=None):
    """A diary reference must not revoke the resource's existing article grants."""
    if visible_articles is None:
        visible_articles = get_visible_article_queryset(request)
    if asset.article_references.filter(article__in=visible_articles).exists():
        return True
    if asset.linked_article_id and visible_articles.filter(pk=asset.linked_article_id).exists():
        return True
    asset_id = str(asset.pk)
    return visible_articles.filter(
        Q(content__contains=f'/api/resource/view/{asset_id}') |
        Q(content__contains=f'/api/resource/download/{asset_id}')
    ).exists()


def can_read_asset(request, asset):
    # Research attachments stay private even if another domain references them.
    # Historical quant references also protect files from deleted research.
    if asset.source_type == 'quant' or asset.quant_references.exists() or asset.mt4_references.exists():
        return bool(request.user and request.user.is_authenticated
                    and asset.uploader == get_current_user_identifier(request))
    if asset.source_type == 'diary' or (is_asset_used_by_diary(asset.pk, include_deleted=True) and not is_asset_used_by_image(asset.pk)):
        if request.user and request.user.is_authenticated and asset.uploader == get_current_user_identifier(request):
            return True
        return can_read_asset_via_article(request, asset)
    if request.user and request.user.is_authenticated and asset.uploader == get_current_user_identifier(request):
        return True
    if request.user and request.user.is_authenticated:
        from system_settings.agent_world.social_models import Moment
        owner = get_current_user_identifier(request)
        images = Moment.objects.filter(owner_id=owner, is_valid=True).values_list('images', flat=True).iterator(chunk_size=128)
        if any(asset.pk in image_ids for image_ids in images):
            return True
    visible_coll_ids = get_visible_anthology_ids(request)
    visible_articles = get_visible_article_queryset(request)
    if can_read_asset_via_article(request, asset, visible_articles):
        return True

    if is_asset_used_by_image(asset.id):
        from article.models import Image

        return Image.objects.filter(
            is_valid=True,
            coll_id__in=visible_coll_ids,
            image_url=f'/api/resource/view/{asset.id}'
        ).exists()

    if is_asset_used_by_visible_author(
        asset.id, visible_articles, visible_coll_ids,
        include_work=bool(request.user and request.user.is_authenticated),
    ):
        return True

    from utils.resource_assets import is_asset_used_by_inventory, is_asset_used_by_catalog_item
    if is_asset_used_by_inventory(asset.id) or is_asset_used_by_catalog_item(asset.id):
        return True

    if is_asset_used_by_prompt(asset.id):
        return request.user and request.user.is_authenticated and asset.uploader == get_current_user_identifier(request)

    if Book.objects.filter(
        Q(asset=asset) | Q(cover_asset=asset),
        is_valid=True,
        anthology__in=get_visible_anthology_ids(request),
    ).exists():
        return True

    return False


class ResourceListView(APIView):
    """资源列表视图"""

    def get(self, request):
        """获取资源列表"""
        try:
            # 获取查询参数
            file_type = request.GET.get('type')
            search_query = request.GET.get('search_query')
            linked = request.GET.get('linked')
            missing = request.GET.get('missing')
            uncompressed = request.GET.get('uncompressed')
            exclude_image_library = request.GET.get('exclude_image_library', '').lower() == 'true'
            sort = request.GET.get('sort')
            source_type = request.GET.get('source_type')
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 20))
            current_user_id = get_current_user_identifier(request)

            queryset = Asset.objects.filter(is_valid=True, uploader=current_user_id)
            if not request.user.is_authenticated:
                queryset = queryset.exclude(Q(source_type='diary') | Q(id__in=get_diary_resource_usage(owner=current_user_id)))
            quant_usage = get_quant_resource_usage(owner=current_user_id) if linked else None
            # 引用关系只在按关联状态筛选时参与过滤，避免每次翻页都做全库扫描。
            article_usage = None
            image_usage = get_image_resource_usage() if linked or exclude_image_library else None
            referenced_resource_ids = set()
            if linked:
                article_usage = get_article_resource_usage()
                referenced_resource_ids = (
                    set(article_usage) | set(image_usage) |
                    set(get_prompt_resource_usage()) | set(get_agent_resource_usage()) |
                    set(quant_usage) | set(get_diary_resource_usage(owner=current_user_id))
                )
                for asset_id, cover_asset_id in Book.objects.filter(is_valid=True).values_list('asset_id', 'cover_asset_id'):
                    referenced_resource_ids.add(asset_id)
                    if cover_asset_id:
                        referenced_resource_ids.add(cover_asset_id)

            # 筛选条件
            if file_type:
                queryset = queryset.filter(file_type=file_type)

            if search_query:
                queryset = queryset.filter(
                    Q(name__icontains=search_query) |
                    Q(original_name__icontains=search_query)
                )

            if linked:
                is_linked = linked.lower() == 'true'
                if is_linked:
                    queryset = queryset.filter(Q(is_linked=True) | Q(id__in=referenced_resource_ids))
                else:
                    queryset = queryset.filter(is_linked=False).exclude(id__in=referenced_resource_ids)

            if source_type:
                queryset = queryset.filter(source_type=source_type)

            if exclude_image_library:
                queryset = queryset.exclude(id__in=image_usage.keys())

            if uncompressed and uncompressed.lower() == 'true':
                # Match the exact marker validation used by the displayed compression badge.
                candidates = queryset.values_list('id', 'metadata')
                compressed_ids = [asset_id for asset_id, metadata in candidates.iterator()
                                  if compression_status(metadata) is not None]
                queryset = queryset.exclude(id__in=compressed_ids)

            if missing and missing.lower() == 'true':
                missing_resource_ids = [
                    asset.id for asset in queryset.only('id', 'file_path')
                    if not os.path.isfile(os.path.join(settings.MEDIA_ROOT, asset.file_path))
                ]
                queryset = queryset.filter(id__in=missing_resource_ids)

            if sort in ('size', '-size'):
                size_order = 'file_size' if sort == 'size' else '-file_size'
                queryset = queryset.order_by(size_order, '-upload_time', 'id')

            # 分页
            paginator = Paginator(queryset, page_size)
            page_obj = paginator.get_page(page)
            page_obj.object_list = page_obj.object_list.prefetch_related(
                Prefetch('linked_article', queryset=Article.objects.only('article_id', 'title', 'coll_id')),
            )

            # 序列化数据
            serializer = AssetSerializer(page_obj, many=True)
            page_resource_ids = {asset['id'] for asset in serializer.data}
            article_lookup_ids = {asset['id'] for asset in serializer.data if not asset['sourceArticle']}
            page_file_paths = {asset.id: asset.file_path for asset in page_obj.object_list}
            page_article_usage = (
                {resource_id: entry for resource_id, entry in article_usage.items() if resource_id in page_resource_ids}
                if article_usage is not None
                else get_article_resource_usage(article_lookup_ids)
            )
            if quant_usage is None:
                quant_usage = get_quant_resource_usage(page_resource_ids, owner=current_user_id)
            page_diary_usage = get_diary_resource_usage(page_resource_ids, owner=current_user_id)
            page_image_usage = ({resource_id: entry for resource_id, entry in image_usage.items() if resource_id in page_resource_ids}
                                if image_usage is not None else get_image_resource_usage(page_resource_ids))
            page_prompt_usage = get_prompt_resource_usage(page_resource_ids)
            page_agent_usage = get_agent_resource_usage(page_resource_ids)
            page_book_usage = {}
            books = Book.objects.filter(
                Q(asset_id__in=page_resource_ids) | Q(cover_asset_id__in=page_resource_ids),
                is_valid=True,
            ).values_list('asset_id', 'cover_asset_id', 'book_id', 'title', 'anthology_id')
            for asset_id, cover_asset_id, book_id, title, anthology_id in books:
                source_book = {
                    'id': book_id,
                    'title': title,
                    'collId': anthology_id,
                }
                if asset_id in page_resource_ids:
                    page_book_usage[asset_id] = {**source_book, 'role': 'file'}
                if cover_asset_id in page_resource_ids:
                    page_book_usage[cover_asset_id] = {**source_book, 'role': 'cover'}
            resources = []
            for asset in serializer.data:
                source_article = asset['sourceArticle'] or page_article_usage.get(asset['id'])
                source_image = page_image_usage.get(asset['id'])
                source_prompt = page_prompt_usage.get(asset['id'])
                source_agent = page_agent_usage.get(asset['id'])
                source_book = page_book_usage.get(asset['id'])
                source_quant = quant_usage.get(asset['id'])
                source_diary = page_diary_usage.get(asset['id'])
                resource_data = {
                    'id': asset['id'],
                    'name': asset['name'],
                    'type': asset['file_type'],
                    'size': asset['file_size'],
                    'date': asset['upload_time'],
                    'linked': asset['is_linked'] or bool(source_article) or bool(source_image) or bool(source_prompt) or bool(source_agent) or bool(source_book) or bool(source_quant) or bool(source_diary),
                    'fileExists': os.path.isfile(os.path.join(settings.MEDIA_ROOT, page_file_paths[asset['id']])),
                    'sourceArticle': source_article,
                    'sourceImage': source_image,
                    'sourcePrompt': source_prompt,
                    'sourceAgent': source_agent,
                    'sourceBook': source_book,
                    'sourceQuant': source_quant,
                    'sourceDiary': source_diary,
                    'sourceType': asset['source_type'],
                    'compression': compression_status(asset['metadata']),
                    'canCompress': request.user.is_authenticated and can_compress_asset(
                        asset['file_type'], asset['file_extension'], asset['metadata'],
                    ),
                }
                resources.append(resource_data)

            # 格式化总文件大小
            def format_size(size):
                """格式化文件大小"""
                for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
                    if size < 1024.0:
                        return {'size': round(size, 1), 'unit': unit}
                    size /= 1024.0
                return {'size': round(size, 1), 'unit': 'PB'}

            # 按类型计算空间大小
            type_sizes = list(queryset.values('file_type').annotate(size=Sum('file_size')))
            total_size = sum(item['size'] or 0 for item in type_sizes)
            formatted_total_size = format_size(total_size)
            formatted_type_sizes = {item['file_type']: format_size(item['size']) for item in type_sizes}

            return success_result({
                'list': resources,
                'total': paginator.count,
                'page': page,
                'pageSize': page_size,
                'hasMore': page_obj.has_next(),
                'totalSize': total_size,  # 总文件大小（字节）
                'formattedTotalSize': formatted_total_size,  # 格式化的总文件大小
                'typeSizes': formatted_type_sizes  # 按类型统计的空间大小
            })

        except Exception:
            logger.exception('Failed to list resources: page=%s', request.query_params.get('page'))
            return error_result(ErrorCode.SYSTEM_ERROR)


class ResourceCreateView(APIView):
    """创建资源视图"""

    def post(self, request):
        """创建新资源"""
        try:
            # 使用序列化器验证和保存数据
            data = request.data
            if isinstance(data, str):
                data = json.loads(data)

            if data.get('source_type') == 'item_icon':
                return valid_result('请使用专用物品图标上传接口', status=400)
            data['uploader'] = get_current_user_identifier(request)

            serializer = AssetSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            asset = serializer.save()

            return success_result({
                'id': asset.id,
                'name': asset.name,
                'type': asset.file_type,
                'size': asset.file_size,
                'date': asset.upload_time.strftime('%Y-%m-%d %H:%M:%S'),
                'linked': asset.is_linked,
                'sourceArticle': None,
                'sourceType': asset.source_type
            })

        except Exception:
            logger.exception('Failed to create resource metadata')
            return error_result(ErrorCode.SYSTEM_ERROR)


class ResourceUpdateView(APIView):
    """更新资源视图"""

    def put(self, request, resource_id):
        """更新资源信息"""
        try:
            try:
                current_user_id = get_current_user_identifier(request)
                asset = Asset.objects.get(id=resource_id, is_valid=True, uploader=current_user_id)
            except Asset.DoesNotExist:
                return error_result(ErrorCode.RESOURCE_NOT_FOUND)

            if (asset.source_type == 'diary' or is_asset_used_by_diary(asset.pk, include_deleted=True)) and not request.user.is_authenticated:
                return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)

            # 使用序列化器验证和更新数据
            data = request.data
            if isinstance(data, str):
                data = json.loads(data)

            # 处理关联文章
            if 'linked_article_id' in data:
                if data['linked_article_id']:
                    try:
                        article = Article.objects.get(
                            article_id=data['linked_article_id'],
                            author=current_user_id,
                            is_valid=True
                        )
                        data['linked_article'] = article.article_id
                        data['is_linked'] = True
                    except Article.DoesNotExist:
                        return error_result(ErrorCode.ARTICLE_NOT_EXIST)
                else:
                    data['linked_article'] = None
                    data['is_linked'] = False

            serializer = AssetSerializer(asset, data=data, partial=True)
            serializer.is_valid(raise_exception=True)
            updated_asset = serializer.save()

            return success_result({
                'id': updated_asset.id,
                'name': updated_asset.name,
                'type': updated_asset.file_type,
                'size': updated_asset.file_size,
                'date': updated_asset.upload_time.strftime('%Y-%m-%d %H:%M:%S'),
                'linked': updated_asset.is_linked,
                'sourceArticle': updated_asset.get_source_info(),
                'sourceType': updated_asset.source_type
            })

        except Exception:
            logger.exception('Failed to update resource: resource_id=%s', resource_id)
            return error_result(ErrorCode.SYSTEM_ERROR)


class ResourceDeleteView(APIView):
    """删除资源视图"""

    @transaction.atomic
    def delete(self, request, resource_id):
        """删除资源（硬删除 + 物理文件删除）"""
        try:
            current_user_id = get_current_user_identifier(request)
            try:
                asset = Asset.objects.select_for_update().get(id=resource_id, is_valid=True, uploader=current_user_id)
            except Asset.DoesNotExist:
                return error_result(ErrorCode.RESOURCE_NOT_FOUND)

            if (asset.source_type == 'diary' or is_asset_used_by_diary(asset.pk, include_deleted=True)) and not request.user.is_authenticated:
                return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)

            # 检查是否已关联文章
            if asset.is_linked:
                return error_result(ErrorCode.RESOURCE_IS_LINKED)

            if is_asset_used_by_image(asset.id):
                return error_result(ErrorCode.RESOURCE_IS_LINKED)

            if is_asset_used_by_article(asset.id):
                return error_result(ErrorCode.RESOURCE_IS_LINKED)

            if is_asset_used_by_agent(asset.id):
                return error_result(ErrorCode.RESOURCE_IS_LINKED)

            if is_asset_used_by_prompt(asset.id):
                return error_result(ErrorCode.RESOURCE_IS_LINKED)
            if is_asset_used_by_diary(asset.id):
                return error_result(ErrorCode.RESOURCE_IS_LINKED, status=409)

            if is_asset_used_by_quant(asset.id):
                return error_result(ErrorCode.RESOURCE_IS_LINKED)

            if Book.objects.filter(Q(asset=asset) | Q(cover_asset=asset), is_valid=True).exists():
                return error_result(ErrorCode.RESOURCE_IS_LINKED)

            # 执行删除 (硬删除)
            if not delete_asset_record_and_file(asset):
                return error_result(ErrorCode.RESOURCE_IS_LINKED, status=409)

            return success_result()

        except Exception:
            logger.exception('Failed to delete resource: resource_id=%s', resource_id)
            return error_result(ErrorCode.SYSTEM_ERROR)


class ResourceDownloadView(APIView):
    """下载资源视图"""
    permission_classes = [AllowAny]

    def get(self, request, resource_id):
        """下载资源文件"""
        try:
            try:
                asset = Asset.objects.get(id=resource_id, is_valid=True)
            except Asset.DoesNotExist:
                return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)

            if not can_read_asset(request, asset):
                return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)

            # 检查文件是否存在并读取文件
            abs_file_path = os.path.join(settings.MEDIA_ROOT, asset.file_path)
            try:
                file_handle = open(abs_file_path, 'rb')
            except FileNotFoundError:
                # A concurrent compression may have switched the path after this read.
                asset = Asset.objects.filter(id=resource_id, is_valid=True).first()
                if not asset or not can_read_asset(request, asset):
                    return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)
                try:
                    file_handle = open(os.path.join(settings.MEDIA_ROOT, asset.file_path), 'rb')
                except FileNotFoundError:
                    return error_result(ErrorCode.RESOURCE_NOT_FOUND, status=404)
            response = FileResponse(
                file_handle,
                content_type=asset.mime_type or 'application/octet-stream',
                as_attachment=(asset.file_type != 'image'),
                filename=asset.original_name,
            )
            # 根据文件类型设置不同的Content-Disposition
            mutable_image = asset.file_type == 'image' and (
                asset.file_extension in SUPPORTED_IMAGE_EXTENSIONS or compression_status(asset.metadata) is not None
            )
            if asset.file_type == 'image':
                response['Cache-Control'] = 'private, no-cache' if mutable_image else 'private, max-age=3600'
            if asset.file_size:
                response['Content-Length'] = asset.file_size
            response['X-Content-Type-Options'] = 'nosniff'
            if (asset.source_type == 'quant' or asset.quant_references.exists() or asset.mt4_references.exists()
                    or asset.article_references.filter(role__in=['source', 'preview']).exists()):
                response['Content-Security-Policy'] = "default-src 'none'; sandbox;"
                response['Cache-Control'] = 'no-store'
            elif mutable_image and asset.file_hash:
                etag = quote_etag(asset.file_hash)
                response['ETag'] = etag
                conditional = get_conditional_response(request, etag=etag, response=response)
                if conditional is not response:
                    file_handle.close()
                    return conditional

            return response

        except Exception:
            logger.exception('Failed to download resource: resource_id=%s', resource_id)
            return error_result(ErrorCode.SYSTEM_ERROR)


class ResourceUploadView(APIView):
    """资源上传视图"""

    def post(self, request):
        """上传资源文件"""
        try:
            if request.data.get('source_type') == 'item_icon':
                return valid_result('请使用专用物品图标上传接口', status=400)
            if 'file' not in request.FILES:
                return error_result(ErrorCode.UPLOAD_RESOURCE_NOT_FOUND)

            uploaded_file = request.FILES['file']
            if uploaded_file.size > 50 * 1024 * 1024 and request.data.get('source_type') != 'diary':
                return error_result(ErrorCode.UPLOAD_RESOURCE_MORE_THAN_MAX_SIZE)
            if request.data.get('source_type') == 'diary':
                from .diary_images import validate_diary_image
                if not request.user.is_authenticated:
                    return valid_result('请登录后上传日记图片', status=401)
                problem = validate_diary_image(uploaded_file)
                if problem:
                    return valid_result(problem, status=400)
            if request.data.get('source_type') == 'quant':
                if not request.user.is_authenticated:
                    return valid_result('请登录后上传量化研究附件', status=401)
                from pathlib import Path
                extension = Path(uploaded_file.name).suffix.lower()
                allowed = {'.py', '.pine', '.mq4', '.mqh', '.mq5', '.ex4', '.ipynb', '.txt', '.md', '.json',
                           '.csv', '.tsv', '.yaml', '.yml', '.pdf', '.html', '.htm', '.zip', '.png', '.jpg', '.jpeg', '.gif', '.webp'}
                if extension not in allowed:
                    return valid_result('暂不支持此量化附件类型，请使用脚本、文档、图片或 ZIP 文件', status=400)
                # A source file is data, never an executable upload. Image bytes must
                # match their declared purpose before exposing inline preview.
                if extension in {'.png', '.jpg', '.jpeg', '.gif', '.webp'}:
                    from PIL import Image as PILImage
                    try:
                        with PILImage.open(uploaded_file) as picture:
                            picture.verify()
                    except Exception:
                        return valid_result('图片文件内容无效', status=400)
                    finally:
                        uploaded_file.seek(0)
                if extension == '.zip':
                    import zipfile
                    if not zipfile.is_zipfile(uploaded_file):
                        uploaded_file.seek(0)
                        return valid_result('ZIP 文件内容无效', status=400)
                    uploaded_file.seek(0)
                elif extension == '.pdf':
                    signature = uploaded_file.read(5)
                    uploaded_file.seek(0)
                    if signature != b'%PDF-':
                        return valid_result('PDF 文件内容无效', status=400)
                elif extension not in {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.ex4'}:
                    sample = uploaded_file.read(65536)
                    uploaded_file.seek(0)
                    valid_text = False
                    encodings = ('utf-16',) if sample.startswith((b'\xff\xfe', b'\xfe\xff')) else ('utf-8-sig', 'gb18030')
                    for encoding in encodings:
                        try:
                            import codecs
                            decoded = codecs.getincrementaldecoder(encoding)().decode(sample, final=False)
                            valid_text = '\x00' not in decoded
                            if valid_text:
                                break
                        except UnicodeError:
                            continue
                    if not valid_text:
                        return valid_result('脚本或文档不是可读取的文本，请以 ZIP 附件保存原件', status=400)

            # 生成唯一文件名
            import uuid
            import hashlib

            source_type = request.data.get('source_type', 'other')
            file_extension = os.path.splitext(uploaded_file.name)[1].lower()
            encoded = None
            agent_upload = source_type == 'agent_art' or (
                source_type in {'content', 'image'} and request.data.get('agent_image') == 'true'
            )
            if agent_upload and file_extension in SUPPORTED_IMAGE_EXTENSIONS and uploaded_file.size <= MAX_IMAGE_BYTES:
                uploaded_file.seek(0)
                encoded = compress_image(uploaded_file.read(), preserve_pixels=source_type == 'agent_art')
                uploaded_file.seek(0)
            file_hash = hashlib.md5()
            for chunk in (encoded.content,) if encoded else uploaded_file.chunks():
                file_hash.update(chunk)
            file_hash_hex = file_hash.hexdigest()

            # 检查是否已存在相同文件
            current_user_id = get_current_user_identifier(request)
            linked_article_id = request.data.get('linked_article_id')
            if linked_article_id and not Article.objects.filter(
                article_id=linked_article_id,
                author=current_user_id,
                is_valid=True,
            ).exists():
                return error_result(ErrorCode.ARTICLE_NOT_EXIST)

            existing_asset = Asset.objects.filter(
                file_hash=file_hash_hex,
                uploader=current_user_id,
                is_valid=True
            ).first()
            if existing_asset:
                try:
                    # 获取关联文章信息（处理可能的异常）
                    source_article = None
                    if existing_asset.linked_article:
                        source_article = existing_asset.get_source_info()

                    return success_result({
                        'id': existing_asset.id,
                        'name': existing_asset.name,
                        'type': existing_asset.file_type,
                        'size': existing_asset.file_size,
                        'date': existing_asset.upload_time.strftime('%Y-%m-%d %H:%M:%S'),
                        'linked': existing_asset.is_linked,
                        'sourceType': existing_asset.source_type,
                        'sourceArticle': source_article,
                        'duplicate': True  # 标记为重复文件
                    })
                except Exception:
                    # 记录异常并返回新上传的文件
                    logger.exception('Failed to process duplicate asset: asset_id=%s', existing_asset.id)
                    # 继续执行上传逻辑，不使用重复文件

            # 确定文件类型
            file_extension = '.webp' if encoded else file_extension
            original_name = uploaded_file.name
            if encoded:
                original_name = webp_filename(original_name)
            mime_type = mimetypes.guess_type(original_name)[0] or 'application/octet-stream'

            # 根据扩展名确定文件类型
            if file_extension in ['.pdf', '.doc', '.docx', '.txt', '.md', '.xls', '.xlsx', '.csv', '.ppt', '.pptx']:
                file_type = 'document'
            elif file_extension in ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.svg', '.webp', '.avif']:
                file_type = 'image'
            elif file_extension in ['.mp3', '.wav', '.flac', '.aac']:
                file_type = 'audio'
            elif file_extension in ['.mp4', '.avi', '.mov', '.wmv', '.flv']:
                file_type = 'video'
            elif file_extension in ['.zip', '.rar', '.7z', '.tar', '.gz']:
                file_type = 'archive'
            elif file_extension in ['.py', '.js', '.html', '.css', '.java', '.cpp', '.pine', '.mq4', '.mqh', '.mq5', '.ipynb']:
                file_type = 'code'
            else:
                file_type = 'other'

            # 创建存储目录
            upload_dir = os.path.join(settings.MEDIA_ROOT, file_type)
            os.makedirs(upload_dir, exist_ok=True)

            # 生成文件名
            file_id = str(uuid.uuid4()).replace('-', '')[:16]
            file_name = f"{file_id}{file_extension}"
            abs_file_path = os.path.join(upload_dir, file_name)
            # 存储相对路径（相对于MEDIA_ROOT）
            rel_file_path = os.path.join(file_type, file_name)

            # 保存文件
            with open(abs_file_path, 'wb+') as destination:
                for chunk in (encoded.content,) if encoded else uploaded_file.chunks():
                    destination.write(chunk)

            # 验证source_type是否合法
            valid_source_types = [choice[0] for choice in Asset.SOURCE_TYPE_CHOICES]
            if source_type not in valid_source_types:
                source_type = 'other'

            # 创建资源数据
            asset_data = {
                'id': file_id,
                'name': original_name,
                'original_name': original_name,
                'file_type': file_type,
                'file_size': len(encoded.content) if encoded else uploaded_file.size,
                'metadata': {COMPRESSION_KEY: encoded.metadata()} if encoded else {},
                'file_path': rel_file_path,  # 存储相对路径
                'file_extension': file_extension,
                'mime_type': mime_type,
                'file_hash': file_hash_hex,
                'uploader': current_user_id,
                'source_type': source_type
            }

            # 处理关联文章
            if linked_article_id:
                asset_data['linked_article'] = linked_article_id
                asset_data['is_linked'] = True

            # 使用序列化器创建资源记录
            serializer = AssetSerializer(data=asset_data)
            serializer.is_valid(raise_exception=True)
            asset = serializer.save()

            return success_result({
                'id': asset.id,
                'name': asset.name,
                'type': asset.file_type,
                'size': asset.formatted_size,
                'date': asset.upload_time.strftime('%Y-%m-%d %H:%M:%S'),
                'linked': asset.is_linked,
                'sourceType': asset.source_type,
                'sourceArticle': asset.get_source_info(),
                'duplicate': False
            })

        except Exception:
            logger.exception('Failed to upload resource: filename=%s', request.FILES.get('file').name if request.FILES.get('file') else '')
            return error_result(ErrorCode.SYSTEM_ERROR)

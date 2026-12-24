from django.shortcuts import get_object_or_404
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from article.models import Article
from utils.drf_utils import get_current_user_identifier
from utils.error_codes import ErrorCode
from utils.response_utils import success_result, error_result
from .models import Category
from .serializers import CategorySerializer


# 自定义分页类
class CategoryPagination(PageNumberPagination):
    page_size = 20  # 默认每页20条
    page_size_query_param = 'page_size'  # 允许通过参数指定每页大小
    max_page_size = 100  # 最大每页100条


def get_current_user_category_queryset(request):
    return Category.objects.filter(
        user_id=get_current_user_identifier(request),
        is_valid=True
    )


class CategoryCreateView(APIView):
    """创建分类接口"""

    def post(self, request):
        # 使用序列化器验证和保存数据
        serializer = CategorySerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        # 保存新的分类
        category = serializer.save()

        # 返回创建的分类数据
        return success_result(data=CategorySerializer(category).data)


class CategoryDetailView(APIView):
    """根据category_id获取分类详情接口"""
    permission_classes = [AllowAny]

    def get(self, request, category_id):
        # 使用category_id查询分类
        category = get_object_or_404(get_current_user_category_queryset(request), category_id=category_id)

        # 返回分类详情
        return success_result(data=CategorySerializer(category).data)


class CategoryListView(APIView):
    """分类列表视图"""
    permission_classes = [AllowAny]
    pagination_class = CategoryPagination

    def get(self, request):
        try:
            # 获取查询参数
            name = request.GET.get('name', '')
            # 移除 include_uncategorized 参数处理

            current_user_id = get_current_user_identifier(request)
            categories = get_current_user_category_queryset(request)

            # 如果有名称过滤条件
            if name:
                categories = categories.filter(name__icontains=name)

            # 按排序值和更新时间排序
            categories = categories.order_by('sort', '-created_at')

            # 准备返回数据
            result_list = []

            # 序列化分类数据
            for category in categories:
                # 统计该分类下的文章数量
                article_count = Article.objects.filter(
                    category=category,
                    author=current_user_id,
                    is_valid=True
                ).count()

                category_data = {
                    'category_id': category.category_id,
                    'name': category.name,
                    'description': category.description,
                    'icon_key': category.icon_key,
                    'theme_id': category.theme_id,
                    'sort': category.sort,
                    'article_count': article_count,
                    'created_at': category.created_at,
                    'updated_at': category.updated_at
                }
                result_list.append(category_data)

            # 移除手动插入未分类的逻辑，现在统一从数据库获取

            return success_result(data=result_list)

        except Exception as e:
            return error_result(error=ErrorCode.SYSTEM_ERROR, data=str(e))


class CategorySortView(APIView):
    """分类排序接口"""

    def put(self, request, category_id):
        try:
            # 获取排序参数
            sort = request.data.get('sort', 0)
            if not isinstance(sort, int) or sort < 1:
                return error_result(error=ErrorCode.PARAM_ERROR, message="排序参数必须是大于0的整数")

            # 获取要排序的分类
            category = get_object_or_404(get_current_user_category_queryset(request), category_id=category_id)

            # 获取当前所有有效分类
            all_categories = list(get_current_user_category_queryset(request).order_by('sort', '-created_at'))

            # 找到当前分类在列表中的位置
            current_index = None
            for i, item in enumerate(all_categories):
                if item.category_id == category_id:
                    current_index = i
                    break

            if current_index is None:
                return error_result(error=ErrorCode.PARAM_ERROR)

            # 确保目标位置在有效范围内
            max_position = len(all_categories)
            target_position = min(max(sort, 1), max_position)
            target_index = target_position - 1  # 转换为0-based索引

            # 从列表中移除当前分类并插入到目标位置
            moved_category = all_categories.pop(current_index)
            all_categories.insert(target_index, moved_category)

            # 重新分配所有分类的sort值，确保连续且唯一
            for i, item in enumerate(all_categories):
                new_sort = i + 1  # 从1开始的连续整数
                if item.sort != new_sort:
                    item.sort = new_sort
                    item.save()

            return success_result()

        except Exception as e:
            return error_result(error=ErrorCode.SYSTEM_ERROR, data=str(e))


class CategoryUpdateView(APIView):
    """分类编辑接口"""

    def put(self, request, category_id):
        try:
            # 获取要编辑的分类
            category = get_object_or_404(get_current_user_category_queryset(request), category_id=category_id)

            # 使用序列化器验证和更新数据
            serializer = CategorySerializer(category, data=request.data, partial=True, context={'request': request})
            serializer.is_valid(raise_exception=True)

            # 保存更新
            updated_category = serializer.save()

            # 返回更新后的数据
            return success_result(data=CategorySerializer(updated_category).data)

        except Exception as e:
            return error_result(error=ErrorCode.SYSTEM_ERROR, data=str(e))


class CategoryDeleteView(APIView):
    """分类删除接口"""

    def delete(self, request, category_id):
        try:
            # 获取要删除的分类
            current_user_id = get_current_user_identifier(request)
            category = get_object_or_404(get_current_user_category_queryset(request), category_id=category_id)
            
            uncategorized = get_current_user_category_queryset(request).filter(
                category_id='uncategorized'
            ).first()
            
            # 将该分类下的所有文章转移到未分类
            article_queryset = Article.objects.filter(
                category=category,
                author=current_user_id,
                is_valid=True
            )
            from system_settings.sync_state import record_bulk_change
            record_bulk_change(article_queryset)
            article_queryset.update(category=uncategorized)

            # 执行逻辑删除
            category.is_valid = False
            category.save()

            return success_result()

        except Exception as e:
            return error_result(error=ErrorCode.SYSTEM_ERROR, data=str(e))

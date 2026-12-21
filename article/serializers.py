import logging
from django.db import transaction

from rest_framework import serializers
from rest_framework.validators import UniqueTogetherValidator

from article.models import Article, ArticlePostComment, ArticlePostRating, Image
from categories.models import Category
from tags.models import Tag
from tags.serializers import TagSerializer
from utils.drf_utils import CurrentUserOrAdminDefault, get_current_user_identifier
from utils.resource_assets import sync_article_content_assets, extract_resource_ids_from_content
from article.html_note_locking import lock_html_owner


logger = logging.getLogger(__name__)


class ArticleSerializer(serializers.ModelSerializer):
    agent_post_category_id = serializers.CharField(source="agent_post_category_ref_id", read_only=True, allow_null=True)
    agent_post_category_name = serializers.CharField(source="agent_post_category_ref.name", read_only=True, default="")
    agent_post_migration_pending = serializers.SerializerMethodField()
    agent_post_juice = serializers.SerializerMethodField()

    def get_agent_post_juice(self, obj):
        if not obj.agent_post_creator_id:
            return "0"
        from system_settings.agent_world.ranking import post_score
        return str(post_score(obj))

    agent_post_creator_profession = serializers.SerializerMethodField()

    def get_agent_post_creator_profession(self, obj):
        if not obj.agent_post_creator_id and not obj.agent_post_creator_name:
            return ""
        from system_settings.models import Agent
        clean_id = str(obj.agent_post_creator_id or '').replace("agent-id:", "").replace("agent:", "")
        cache = self.context.setdefault('_agent_professions', {})
        cache_key = (clean_id, obj.agent_post_creator_name or '')
        if cache_key in cache:
            return cache[cache_key]
        try:
            agent = None
            if clean_id:
                agent = Agent.objects.filter(id=clean_id).select_related('profession').first()
            if not agent and obj.agent_post_creator_name:
                agent = Agent.objects.filter(name=obj.agent_post_creator_name).select_related('profession').first()
            if agent and agent.profession:
                cache[cache_key] = agent.profession.name
        except Exception:
            pass
        cache.setdefault(cache_key, "")
        return cache[cache_key]

    def get_agent_post_migration_pending(self, obj):
        return obj.agent_post_category_ref_id is None

    """
    文章序列化器
    """
    content_format = serializers.CharField(read_only=True)

    def validate(self, attrs):
        if self.instance and self.instance.content_format == 'html':
            if 'content' in attrs and attrs['content'] != self.instance.content:
                raise serializers.ValidationError('原样 HTML 正文只读，请转换为可编辑笔记。')
            if 'assets' in attrs or attrs.get('is_valid') is False:
                raise serializers.ValidationError('请使用 HTML 笔记专用删除操作。')
            if attrs.get('coll_id', self.instance.coll_id) != self.instance.coll_id:
                if self.instance.children.filter(is_valid=True).exists():
                    raise serializers.ValidationError('包含子文章时不能跨文集移动。')
                attrs['parent'] = None
        return super().validate(attrs)

    # 标签字段，接收前端传递的标签名称数组（写入）
    tags = serializers.ListField(
        child=serializers.CharField(max_length=30),
        allow_null=True,
        allow_empty=True,
        required=False,
        write_only=True
    )

    # 附件字段，接收前端传递的附件ID数组（写入）
    assets = serializers.ListField(
        child=serializers.CharField(max_length=32),
        allow_null=True,
        allow_empty=True,
        required=False,
        write_only=True
    )

    # 标签详情，用于返回标签完整信息（读取）
    tag_details = TagSerializer(source='tags', many=True, read_only=True)

    # 分类详情，用于返回分类完整信息（读取）
    category_detail = serializers.SerializerMethodField(read_only=True)

    # 作者字段，设置默认值为"admin"
    author = serializers.HiddenField(
        default=CurrentUserOrAdminDefault()
    )

    # 直接接收前端传递的categoryId和parentId
    category_id = serializers.CharField(
        allow_null=True,
        allow_blank=True,
        required=False,
        write_only=True
    )

    parent_id = serializers.CharField(
        allow_null=True,
        allow_blank=True,
        required=False,
        write_only=True
    )

    # 父级文章详情，用于返回父级文章信息（读取）
    parent_detail = serializers.SerializerMethodField(read_only=True)

    # 附件列表，用于返回关联的附件信息（读取）
    attachments = serializers.SerializerMethodField(read_only=True)

    post_comment_count = serializers.SerializerMethodField(read_only=True)
    agent_post_rating_count = serializers.SerializerMethodField(read_only=True)
    my_agent_post_rating = serializers.SerializerMethodField(read_only=True)

    def _lock_html_resources(self, content, previous_content=''):
        """Do not let a guessed private HTML resource URL grant public access."""
        from assets.models import Asset
        from article.access import get_visible_article_queryset
        from article.models import ArticleAsset
        request = self.context.get('request')
        ids = extract_resource_ids_from_content(content)
        from django.db.models import Q
        html_asset_ids = ArticleAsset.objects.filter(article__content_format='html').values_list('asset_id', flat=True)
        assets = Asset.objects.select_for_update().filter(pk__in=ids).filter(Q(metadata__html_import_owned=True) | Q(pk__in=html_asset_ids)).order_by('pk')
        for asset in assets:
            if not asset.is_valid:
                raise serializers.ValidationError('引用的 HTML 素材已删除。')
            if request and asset.uploader != get_current_user_identifier(request):
                if not ArticleAsset.objects.filter(asset=asset, article__in=get_visible_article_queryset(request)).exists():
                    raise serializers.ValidationError('没有权限引用此 HTML 素材。')
        new_ids = ids - extract_resource_ids_from_content(previous_content)
        if new_ids and Asset.objects.filter(pk__in=new_ids, is_valid=True).count() != len(new_ids):
            raise serializers.ValidationError('引用的资源不存在或已删除。')

    @transaction.atomic
    def create(self, validated_data):
        lock_html_owner(validated_data.get('author', 'admin'))
        self._lock_html_resources(validated_data.get('content', ''))
        # 1. 这里的 pop 操作非常关键！
        # 它将 tags 和 assets 从验证数据中取出，防止 DRF 的默认 create 方法尝试直接保存它导致报错
        tags_names = validated_data.pop('tags', [])
        assets_ids = validated_data.pop('assets', [])

        # 2. 创建文章实例
        article = super().create(validated_data)

        # 3. 手动处理标签逻辑
        self._handle_tags(article, tags_names)

        # 4. 手动处理附件逻辑
        self._handle_assets(article, assets_ids)
        sync_article_content_assets(article)

        return article

    @transaction.atomic
    def update(self, instance, validated_data):
        lock_html_owner(instance.author)
        instance = Article.objects.select_for_update().get(pk=instance.pk)
        if not instance.is_valid:
            raise serializers.ValidationError('文章已删除。')
        self._lock_html_resources(validated_data.get('content', instance.content), instance.content)
        # 更新时同样需要接管 tags 和 assets
        tags_names = validated_data.pop('tags', None)
        assets_ids = validated_data.pop('assets', None)

        article = super().update(instance, validated_data)

        if tags_names is not None:
            self._handle_tags(article, tags_names)

        if assets_ids is not None:
            self._handle_assets(article, assets_ids)

        sync_article_content_assets(article)

        return article

    def _handle_tags(self, article, tags_names):
        """
        统一处理标签的查找与创建逻辑
        """
        if not tags_names:
            article.tags.clear()
            return

        tag_objects = []
        request = self.context.get('request')

        # 确定当前业务用户ID，统一使用 UserProfile.userid。
        current_user_id = get_current_user_identifier(request)

        for name in tags_names:
            name = name.strip()
            if not name:
                continue

            # 1. 查找逻辑：优先找当前用户标签，再用 admin 公共标签兜底
            tag = Tag.objects.filter(name=name, user_id=current_user_id).first()
            if not tag and current_user_id != 'admin':
                tag = Tag.objects.filter(name=name, user_id='admin').first()

            # 2. 如果不存在，则创建新标签
            if not tag:
                # 使用 TagSerializer 进行创建以确保符合校验规则
                # 注意：这里需要确保 TagSerializer 已正确导入
                try:
                    tag_data = {'name': name}
                    # 传入 context 以便 TagSerializer 能处理 CurrentUserOrAdminDefault
                    tag_ser = TagSerializer(data=tag_data, context=self.context)
                    if tag_ser.is_valid():
                        tag = tag_ser.save()
                except Exception as e:
                    # 忽略创建失败的标签，避免打断文章保存
                    logger.exception('Failed to create article tag: name=%s', name)
                    continue

            if tag:
                tag_objects.append(tag)

        # 3. 建立关联
        article.tags.set(tag_objects)

    def _handle_assets(self, article, assets_ids):
        """
        统一处理附件的关联逻辑
        """
        from assets.models import Asset

        if not assets_ids:
            # 清空所有附件关联
            assets = Asset.objects.filter(linked_article=article, source_type='attachment')
            for asset in assets:
                asset.linked_article = None
                asset.is_linked = False
                asset.save()
            return

        # 先移除所有现有关联
        assets = Asset.objects.filter(linked_article=article, source_type='attachment')
        for asset in assets:
            asset.linked_article = None
            asset.is_linked = False
            asset.save()

        # 关联新的附件
        request = self.context.get('request')
        current_user_id = get_current_user_identifier(request)
        for asset_id in assets_ids:
            try:
                asset = Asset.objects.get(
                    id=asset_id,
                    uploader=current_user_id,
                    source_type='attachment',
                    is_valid=True,
                )
                asset.linked_article = article
                asset.is_linked = True
                asset.save()
            except Asset.DoesNotExist:
                # 忽略不存在的附件
                continue

    class Meta:
        model = Article
        fields = [
            'article_id', 'title', 'content', 'coll_id', 'content_format', 'creation_source',
            'author', 'created_at', 'updated_at', 'permission', 'is_valid',
            'read_count', 'category_id', 'sort', 'parent_id', 'tags', 'assets',
            'tag_details', 'category_detail', 'parent_detail', 'attachments',
            'word_count', 'read_time', 'word_count', 'read_time',
            'source_url', 'is_polishing', 'is_rag_synced', 'last_rag_synced_at',
            'mind_map', 'post_summary', 'agent_post_creator_id',
            'agent_post_creator_name', 'agent_post_creator_avatar', 'agent_post_creator_profession',
            'agent_post_category', 'agent_post_category_id', 'agent_post_category_name', 'agent_post_migration_pending', 'agent_post_juice', 'agent_post_rating', 'agent_post_rating_count',
            'my_agent_post_rating', 'post_comment_count', 'agent_post_has_been_read'
        ]
        # 只读字段
        read_only_fields = ['article_id', 'created_at', 'updated_at', 'read_count', 'tag_details', 'category_detail',
                            'parent_detail', 'attachments', 'is_polishing', 'is_rag_synced', 'last_rag_synced_at',
                            'mind_map', 'agent_post_creator_profession', 'agent_post_rating_count', 'my_agent_post_rating', 'post_comment_count', 'agent_post_has_been_read']

        validators = [
            UniqueTogetherValidator(
                queryset=Article.objects.all(),
                fields=['author', 'coll_id', 'title'],
                message="文章标题已存在"
            )
        ]

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # 还原 author 字段在序列化输出中的展示
        ret['author'] = instance.author
        ret['can_edit_content'] = instance.content_format == 'markdown'
        ret['can_annotate'] = instance.content_format == 'markdown'
        if instance.content_format == 'html':
            ret['preview_url'] = f'/api/article/html-preview/{instance.pk}'
            references = getattr(instance, '_list_html_download_sources', None)
            if references is None:
                source = (instance.asset_references.filter(role='package', asset__is_valid=True).first()
                          or instance.asset_references.filter(role='source', asset__is_valid=True).first())
            else:
                source = (next((ref for ref in references if ref.role == 'package'), None)
                          or next((ref for ref in references if ref.role == 'source'), None))
            ret['download_url'] = f'/api/resource/download/{source.asset_id}' if source else None
        
        # 增加 author_name (优先展示昵称)；列表序列化时按作者缓存，避免逐篇查 UserProfile
        from user.models import UserProfile
        author_name_cache = self.context.setdefault('_author_names', {})
        if instance.author not in author_name_cache:
            profile = UserProfile.objects.filter(userid=instance.author).select_related('user').first()
            if not profile and instance.author == 'admin':
                profile = UserProfile.objects.filter(user__username='admin').select_related('user').first()
            author_name_cache[instance.author] = (
                (profile.nickname or profile.user.first_name or profile.user.username) if profile else instance.author
            )
        ret['author_name'] = author_name_cache[instance.author]

        return ret


    def validate_category_id(self, value):
        # 验证分类ID是否真实存在
        if not value:
            return None

        request = self.context.get('request')
        current_user_id = get_current_user_identifier(request)
        try:
            Category.objects.get(category_id=value, user_id=current_user_id, is_valid=True)
        except Category.DoesNotExist:
            raise serializers.ValidationError(f"分类不存在: '{value}'")

        return value

    def validate_parent_id(self, value):
        # 验证父级文章ID是否存在于Article表中
        if not value:
            return None

        try:
            Article.objects.get(article_id=value)
        except Article.DoesNotExist:
            raise serializers.ValidationError(f"父级文章不存在：'{value}'")

        # 检查父级文章ID是否与当前编辑的文章ID相同，防止循环引用
        if self.instance and self.instance.article_id == value:
            raise serializers.ValidationError("父级文章不能是当前文章自身")

        return value

    def get_category_detail(self, obj):
        """
        返回分类详情信息
        """
        if obj.category:
            return {
                'category_id': obj.category.category_id,
                'name': obj.category.name,
                'theme_id': obj.category.theme_id,
                'icon_key': obj.category.icon_key
            }
        return None

    def get_parent_detail(self, obj):
        """
        返回父级文章详情信息
        """
        if obj.parent:
            return {
                'article_id': obj.parent.article_id,
                'title': obj.parent.title
            }
        return None

    @staticmethod
    def _prefetched_related(obj, name):
        """返回 prefetch_related 已加载的关联对象；未预取时返回 None，保持回退查询。"""
        cache = getattr(obj, '_prefetched_objects_cache', None)
        return cache.get(name) if cache else None

    def get_attachments(self, obj):
        """
        返回关联的附件列表
        """
        from assets.models import Asset

        # 获取关联的附件
        # 修改：增加 source_type='attachment' 过滤，排除内容资源（如正文图片）
        prefetched = self._prefetched_related(obj, 'asset_set')
        if prefetched is not None:
            assets = [asset for asset in prefetched if asset.is_valid and asset.source_type == 'attachment']
        else:
            assets = list(Asset.objects.filter(linked_article=obj, is_valid=True, source_type='attachment'))

        # 构造附件数据
        assets_data = []
        for asset in assets:
            assets_data.append({
                'id': asset.id,
                'name': asset.name,
                'type': asset.file_type,
                'size': asset.file_size,
                'date': asset.upload_time.strftime('%Y-%m-%d %H:%M:%S'),
                'linked': asset.is_linked,
                'sourceType': asset.source_type,
                'url': f'/api/resource/download/{asset.id}'  # 添加下载链接
            })

        return assets_data

    def get_post_comment_count(self, obj):
        prefetched = self._prefetched_related(obj, 'post_comments')
        if prefetched is not None:
            return sum(1 for comment in prefetched if comment.is_valid)
        return ArticlePostComment.objects.filter(article=obj, is_valid=True).count()

    def get_agent_post_rating_count(self, obj):
        prefetched = self._prefetched_related(obj, 'post_ratings')
        if prefetched is not None:
            return sum(1 for rating in prefetched if rating.is_valid)
        return ArticlePostRating.objects.filter(article=obj, is_valid=True).count()

    def get_my_agent_post_rating(self, obj):
        request = self.context.get('request')
        if not request or not request.user or not request.user.is_authenticated:
            return None
        rater_id = get_current_user_identifier(request)
        prefetched = self._prefetched_related(obj, 'post_ratings')
        if prefetched is not None:
            for rating in prefetched:
                if rating.is_valid and rating.rater_id == rater_id:
                    return rating.rating
            return None
        rating = ArticlePostRating.objects.filter(article=obj, rater_id=rater_id, is_valid=True).first()
        return rating.rating if rating else None


class ArticleSummarySerializer(ArticleSerializer):
    """列表/卡片投影：剔除正文与思维导图，避免一次列表请求传输全部文章大字段。"""

    class Meta(ArticleSerializer.Meta):
        fields = [field for field in ArticleSerializer.Meta.fields if field not in ('content', 'mind_map')]


class ArticlePostCommentSerializer(serializers.ModelSerializer):
    reply_count = serializers.SerializerMethodField()

    def get_reply_count(self, obj):
        reply_counts = self.context.get('reply_counts')
        if reply_counts is not None:
            return reply_counts.get(obj.pk, 0)
        return ArticlePostComment.objects.filter(article_id=obj.article_id, root_comment_id=obj.pk, is_valid=True).count()

    rating = serializers.SerializerMethodField()

    def get_rating(self, obj):
        return self.context.get('comment_ratings', {}).get(obj.pk)

    class Meta:
        model = ArticlePostComment
        fields = [
            'comment_id', 'article', 'content', 'creator_id', 'creator_name',
            'creator_avatar', 'created_at', 'updated_at', 'rating', 'actor_agent_id', 'parent_comment_id', 'root_comment_id', 'reply_to_actor_id', 'reply_count'
        ]
        read_only_fields = fields


class AgentPostLatestCommentSerializer(serializers.ModelSerializer):
    article_id = serializers.CharField(source='article.article_id', read_only=True)
    post_title = serializers.CharField(source='article.title', read_only=True)
    agent_name = serializers.CharField(source='creator_name', read_only=True)
    agent_avatar = serializers.CharField(source='creator_avatar', read_only=True)

    class Meta:
        model = ArticlePostComment
        fields = [
            'comment_id', 'article_id', 'post_title', 'content',
            'agent_name', 'agent_avatar', 'created_at'
        ]
        read_only_fields = fields


class ArticleTreeSerializer(serializers.ModelSerializer):
    """
    树形结构文章序列化器
    """
    children = serializers.SerializerMethodField()
    date = serializers.SerializerMethodField()
    content = serializers.SerializerMethodField()

    class Meta:
        model = Article
        fields = [
            'article_id', 'title', 'content', 'coll_id',
            'author', 'created_at', 'updated_at', 'permission', 'is_valid',
            'read_count', 'category_id', 'sort', 'parent_id', 'children', 'date',
            'word_count', 'read_time', 'content_format', 'creation_source'
        ]
        # 只读字段
        read_only_fields = ['article_id', 'created_at', 'updated_at', 'read_count', 'children', 'date', 'word_count',
                            'read_time']

    def get_content(self, obj):
        """
        目录树仅需提供结构与元信息，省略正文以极大降低载荷与内存消耗
        """
        return ""

    def get_date(self, obj):
        """
        返回格式化的日期，用于前端显示
        """
        return obj.created_at.strftime('%Y-%m-%d')

    def get_children(self, obj):
        """
        递归获取子文章
        """
        children_map = self.context.get('children_map')
        if children_map is not None:
            children = children_map.get(obj.article_id, [])
            return ArticleTreeSerializer(children, many=True, context=self.context).data

        # 获取当前文章的所有有效子文章，并按sort和更新时间排序
        request = self.context.get('request')
        if request:
            from article.access import get_visible_article_queryset
            children = get_visible_article_queryset(request).filter(parent=obj)
        else:
            children = Article.objects.filter(parent=obj, is_valid=True)
        return ArticleTreeSerializer(children.order_by('sort', '-updated_at'), many=True, context=self.context).data


class ImageSerializer(serializers.ModelSerializer):
    """
    图片序列化器
    """
    image_url = serializers.CharField(max_length=500)
    shooting_time = serializers.DateTimeField(required=False, allow_null=True)
    tags_list = serializers.SerializerMethodField(read_only=True)
    shooting_time_str = serializers.SerializerMethodField(read_only=True)
    location_id = serializers.CharField(required=False, allow_blank=True, allow_null=True, write_only=True)
    location_detail = serializers.SerializerMethodField(read_only=True)
    author_nickname = serializers.SerializerMethodField(read_only=True)

    # 标签字段，接收前端传递的逗号分隔字符串（写入）
    tags = serializers.CharField(
        allow_blank=True,
        required=False,
        write_only=True
    )

    def get_tags_list(self, obj):
        """返回标签列表"""
        return obj.get_tags_list()

    def get_shooting_time_str(self, obj):
        """返回格式化的拍摄日期"""
        if obj.shooting_time:
            return obj.shooting_time.strftime('%Y-%m-%d')
        return None

    def to_representation(self, instance):
        # 旧照片和跨设备合并的副本可能保留改名前的名称，始终优先使用关联城市。
        result = super().to_representation(instance)
        if instance.location_id:
            result.update(country=instance.location.country, city=instance.location.city,
                          latitude=self.fields['latitude'].to_representation(instance.location.latitude),
                          longitude=self.fields['longitude'].to_representation(instance.location.longitude))
        return result

    def get_location_detail(self, obj):
        if not obj.location:
            return None
        return {
            'id': obj.location.id,
            'country': obj.location.country,
            'city': obj.location.city,
            'latitude': obj.location.latitude,
            'longitude': obj.location.longitude,
        }

    def get_author_nickname(self, obj):
        from user.models import UserProfile

        cache = self.context.setdefault('_image_author_nicknames', {})
        if obj.author in cache:
            return cache[obj.author]
        profile = UserProfile.objects.filter(userid=obj.author).select_related('user').first()
        if profile:
            nickname = profile.nickname or profile.user.first_name or profile.user.username
        elif obj.author == 'admin':
            profile = UserProfile.objects.filter(user__username='admin').select_related('user').first()
            nickname = (profile.nickname or profile.user.first_name or profile.user.username) if profile else obj.author
        else:
            nickname = obj.author
        cache[obj.author] = nickname
        return nickname

    def validate(self, attrs):
        country = attrs.get('country')
        city = attrs.get('city')
        place_name = attrs.get('place_name')
        focal_length = attrs.get('focal_length')
        location_id = attrs.pop('location_id', None)

        if country is not None:
            attrs['country'] = country.strip()
        if city is not None:
            attrs['city'] = city.strip()
        if place_name is not None:
            attrs['place_name'] = place_name.strip()
        if focal_length is not None:
            attrs['focal_length'] = focal_length.strip()
            if attrs['focal_length'] and not attrs['focal_length'].isdigit():
                raise serializers.ValidationError({'focal_length': '焦段只能输入数字'})
        if location_id:
            from system_settings.models import GeoLocation

            try:
                location = GeoLocation.objects.get(id=location_id)
            except GeoLocation.DoesNotExist:
                raise serializers.ValidationError({'location_id': '拍摄地点不存在'})

            attrs['location'] = location
            attrs['country'] = location.country
            attrs['city'] = location.city
            attrs['latitude'] = location.latitude
            attrs['longitude'] = location.longitude
        elif location_id == '':
            attrs['location'] = None
            attrs['latitude'] = None
            attrs['longitude'] = None

        return attrs

    class Meta:
        model = Image
        fields = [
            'image_id', 'title', 'description', 'image_url', 'coll_id',
            'shooting_time', 'shooting_time_str', 'country', 'city', 'place_name',
            'location', 'location_id', 'location_detail', 'latitude', 'longitude',
            'focal_length', 'photo_group_id', 'group_index', 'tags', 'tags_list',
            'author', 'author_nickname', 'created_at', 'updated_at', 'is_valid'
        ]
        read_only_fields = [
            'image_id', 'author', 'created_at', 'updated_at',
            'is_valid', 'tags_list', 'shooting_time_str', 'location', 'location_detail', 'author_nickname',
            'latitude', 'longitude'
        ]

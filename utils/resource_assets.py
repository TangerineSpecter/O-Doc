import logging
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlparse

from django.conf import settings


RESOURCE_VIEW_PREFIX = '/api/resource/view/'
RESOURCE_DOWNLOAD_PREFIX = '/api/resource/download/'
RESOURCE_URL_RE = re.compile(r'/api/resource/(?:view|download)/([^)\]\s"\'<>?#]+)')
logger = logging.getLogger(__name__)


def get_resource_view_url(resource_id):
    return f'{RESOURCE_VIEW_PREFIX}{resource_id}'


def extract_resource_id_from_url(url):
    if not url:
        return None

    try:
        path = unquote(urlparse(url).path)
    except (TypeError, ValueError):
        return None
    if path.startswith(RESOURCE_VIEW_PREFIX):
        resource_id = path[len(RESOURCE_VIEW_PREFIX):].strip('/')
        return resource_id or None

    if path.startswith(RESOURCE_DOWNLOAD_PREFIX):
        resource_id = path[len(RESOURCE_DOWNLOAD_PREFIX):].strip('/')
        return resource_id or None

    return None


def extract_resource_id_from_view_url(url):
    return extract_resource_id_from_url(url)


def extract_resource_ids_from_content(content):
    if not content:
        return set()

    return {
        unquote(match.group(1)).strip('/')
        for match in RESOURCE_URL_RE.finditer(content)
        if match.group(1).strip('/')
    }


def is_asset_used_by_article(resource_id, exclude_article_id=None, *, include_deleted=False):
    from article.models import Article, ArticleAsset
    from django.db.models import Q

    references = ArticleAsset.objects.filter(asset_id=resource_id)
    articles = Article.objects.all()
    if not include_deleted:
        references = references.filter(article__is_valid=True)
        articles = articles.filter(is_valid=True)
    if exclude_article_id:
        references = references.exclude(article_id=exclude_article_id)
    if references.exists():
        return True

    queryset = articles.filter(Q(content__contains=get_resource_view_url(resource_id))
                               | Q(content__contains=f'{RESOURCE_DOWNLOAD_PREFIX}{resource_id}'))
    if exclude_article_id:
        queryset = queryset.exclude(article_id=exclude_article_id)

    return queryset.exists()


def get_article_resource_usage(resource_ids=None):
    """按资源 ID 返回引用它的文章；给定 ID 且结构化引用已覆盖时不再扫描正文。"""
    from article.models import Article, ArticleAsset

    resource_id_filter = set(resource_ids) if resource_ids is not None else None

    references = ArticleAsset.objects.filter(article__is_valid=True)
    if resource_id_filter is not None:
        references = references.filter(asset_id__in=resource_id_filter)
    reference_usage = {}
    for asset_id, article_id, title, coll_id in references.values_list(
        'asset_id', 'article_id', 'article__title', 'article__coll_id',
    ):
        reference_usage.setdefault(asset_id, {
            'id': article_id,
            'title': title,
            'collId': coll_id,
        })

    # 全量统计或结构化引用未覆盖（历史数据）时才扫描正文，保持原有优先级：正文优先。
    needs_content_scan = resource_id_filter is None or bool(resource_id_filter - reference_usage.keys())
    usage = {}
    if needs_content_scan:
        queryset = Article.objects.filter(
            is_valid=True,
            content__contains='/api/resource/',
        ).only('article_id', 'title', 'coll_id', 'content')
        for article in queryset:
            for resource_id in extract_resource_ids_from_content(article.content):
                if resource_id_filter is not None and resource_id not in resource_id_filter:
                    continue
                usage.setdefault(resource_id, {
                    'id': article.article_id,
                    'title': article.title,
                    'collId': article.coll_id,
                })

    for resource_id, entry in reference_usage.items():
        usage.setdefault(resource_id, entry)
    return usage


def sync_article_content_assets(article):
    from assets.models import Asset
    from article.models import ArticleAsset

    resource_ids = extract_resource_ids_from_content(article.content)
    if article.content_format == 'markdown':
        ArticleAsset.objects.filter(article=article, role='material').exclude(asset_id__in=resource_ids).delete()
        if article.enforce_note_privacy:
            for asset_id in Asset.objects.filter(pk__in=resource_ids, is_valid=True).values_list('pk', flat=True):
                ArticleAsset.objects.get_or_create(article=article, asset_id=asset_id, role='material')
    Asset.objects.filter(
        linked_article=article,
        source_type='content',
    ).exclude(id__in=resource_ids).update(linked_article=None, is_linked=False)

    if resource_ids:
        Asset.objects.filter(
            id__in=resource_ids,
            is_valid=True,
            source_type='content',
        ).update(linked_article=article, is_linked=True)


def is_asset_used_by_image(resource_id, exclude_image_id=None):
    from article.models import Image

    if not resource_id:
        return False
    queryset = Image.objects.filter(is_valid=True)
    if exclude_image_id:
        queryset = queryset.exclude(image_id=exclude_image_id)
    if queryset.filter(image_url__in=[get_resource_view_url(resource_id), f'{RESOURCE_DOWNLOAD_PREFIX}{resource_id}']).exists():
        return True
    # Historical imports can store absolute resource URLs or query strings.
    # Parse candidates to avoid mistaking one resource ID for a prefix of another.
    return any(extract_resource_id_from_url(url) == resource_id for url in
               queryset.filter(image_url__contains=resource_id).values_list('image_url', flat=True).iterator())


def get_image_resource_usage(resource_ids=None):
    from article.models import Image

    # Historical rows may use absolute URLs, download links or query strings.
    queryset = Image.objects.filter(is_valid=True, image_url__contains='/api/resource/')

    usage = {}
    for image in queryset.only('image_id', 'title', 'coll_id', 'image_url'):
        resource_id = extract_resource_id_from_url(image.image_url)
        if not resource_id:
            continue
        if resource_ids is not None and resource_id not in resource_ids:
            continue
        usage.setdefault(resource_id, {
            'id': image.image_id,
            'title': image.title,
            'collId': image.coll_id,
        })

    return usage


def get_prompt_resource_usage(resource_ids=None):
    from prompts.models import PromptResultImage

    queryset = PromptResultImage.objects.filter(
        usage__is_valid=True,
        usage__template__is_valid=True,
    ).order_by('-usage__created_at', 'sort', 'created_at')
    if resource_ids is not None:
        queryset = queryset.filter(asset_id__in=set(resource_ids))

    usage = {}
    for asset_id, template_id, title in queryset.values_list('asset_id', 'usage__template_id', 'usage__template__title'):
        usage.setdefault(asset_id, {
            'id': template_id,
            'title': title,
        })
    return usage


def is_asset_used_by_agent(resource_id):
    from prompts.models import ImageGenerationTask
    from django.db.models.fields.json import KeyTextTransform
    # Keep the ordered references needed to inspect/recover a battle-head task.
    references = ImageGenerationTask.objects.filter(
        request_data__scene__in=['battle_head', 'loadout_portrait', 'tournament_illustration'], request_data__icontains=resource_id,
    ).values_list('request_data', flat=True)
    if any(resource_id in data.get('reference_image_ids', []) for data in references):
        return True
    from system_settings.agent_world.tournament_models import TournamentIllustration
    if TournamentIllustration.objects.filter(asset_id=resource_id).exists():
        return True
    from system_settings.agent_world.social_models import Moment
    if any(resource_id in row.images for row in Moment.objects.filter(is_valid=True).only('images')):
        return True
    from django.db.models import Q
    from system_settings.models import Agent, AgentActivity
    from article.models import Article, ArticleAnnotation, ArticleAnnotationComment, ArticlePostComment, ArticlePostRating, ImageReview

    if is_asset_used_by_inventory(resource_id) or is_asset_used_by_catalog_item(resource_id):
        return True

    # Avatars can also be stored as download links or absolute URLs; historical
    # snapshots must protect the original file after the resident changes avatar.
    appearance_fields = ('source_asset_id', 'cutout_asset_id', 'head_asset_id', 'character_asset_id')
    condition = (Q(avatar__contains=resource_id) | Q(full_body_image__contains=resource_id)
                 | Q(loadout_portrait__contains=resource_id))
    for field in appearance_fields:
        condition |= Q(**{f'battle_appearance__{field}': resource_id})
    for avatar, full_body, portrait, appearance in Agent.objects.filter(condition).order_by().values_list(
        'avatar', 'full_body_image', 'loadout_portrait', 'battle_appearance',
    ).iterator():
        if (any(extract_resource_id_from_url(value) == resource_id for value in (avatar, full_body, portrait))
                or (isinstance(appearance, dict) and any(appearance.get(field) == resource_id for field in appearance_fields))):
            return True

    url_fields = (
        (AgentActivity.objects.annotate(_snapshot_avatar=KeyTextTransform.from_lookup(
            'metadata__agentSnapshot__avatar')), ('_snapshot_avatar',)),
        (Article.objects.all(), ('agent_post_creator_avatar',)),
        (ArticlePostComment.objects.all(), ('creator_avatar',)),
        (ArticlePostRating.objects.all(), ('rater_avatar',)),
        (ArticleAnnotation.objects.all(), ('creator_avatar',)),
        (ArticleAnnotationComment.objects.all(), ('creator_avatar',)),
        (ImageReview.objects.all(), ('agent_avatar',)),
    )
    for queryset, fields in url_fields:
        condition = Q()
        for field in fields:
            condition |= Q(**{f'{field}__contains': resource_id})
        candidates = queryset.filter(condition).order_by().values_list(*fields).iterator()
        if any(isinstance(value, str) and extract_resource_id_from_url(value) == resource_id
               for values in candidates for value in values):
            return True
    return False


def is_asset_used_by_visible_author(resource_id, visible_articles, visible_coll_ids, *, include_work=False):
    """历史头像的读取权限取决于所属内容，不能复用全量删除保护。"""
    from system_settings.models import Agent, AgentActivity
    from article.models import ArticleAnnotation, ArticleAnnotationComment, ArticlePostComment, ArticlePostRating, ImageReview
    from django.db.models import Q

    url = get_resource_view_url(resource_id)
    visible_activities = Q(artifact_article_id__in=visible_articles.values_list('pk', flat=True))
    if include_work:
        visible_activities |= Q(activity_type='work')
    return (
        Agent.objects.filter(Q(avatar=url) | Q(full_body_image=url)).exists()
        or visible_articles.filter(agent_post_creator_avatar=url).exists()
        or ArticlePostComment.objects.filter(creator_avatar=url, article__in=visible_articles).exists()
        or ArticlePostRating.objects.filter(rater_avatar=url, article__in=visible_articles).exists()
        or ArticleAnnotation.objects.filter(creator_avatar=url, article__in=visible_articles).exists()
        or ArticleAnnotationComment.objects.filter(creator_avatar=url, annotation__article__in=visible_articles).exists()
        or ImageReview.objects.filter(agent_avatar=url, image__is_valid=True, image__coll_id__in=visible_coll_ids).exists()
        or AgentActivity.objects.filter(visible_activities, metadata__agentSnapshot__avatar=url).exists()
    )


def is_asset_used_by_prompt(resource_id):
    """已关联提示词效果（包括回收站记录）的资源不可从资源库直接删除。"""
    from prompts.models import PromptResultImage
    return PromptResultImage.objects.filter(asset_id=resource_id).exists()


def get_agent_resource_usage(resource_ids=None):
    from system_settings.models import Agent
    from django.db.models import Q

    prefix = RESOURCE_VIEW_PREFIX
    queryset = Agent.objects.filter(Q(avatar__startswith=prefix) | Q(full_body_image__startswith=prefix) | Q(loadout_portrait__startswith=prefix)
                                    | Q(battle_appearance__source_asset_id__isnull=False)
                                    | Q(battle_appearance__cutout_asset_id__isnull=False)
                                    | Q(battle_appearance__head_asset_id__isnull=False)
                                    | Q(battle_appearance__character_asset_id__isnull=False))

    usage = {}
    from prompts.models import ImageGenerationTask
    image_tasks = list(ImageGenerationTask.objects.filter(request_data__scene__in=['battle_head', 'loadout_portrait']).values('agent_key', 'request_data'))
    names = dict(Agent.objects.filter(pk__in={task['agent_key'] for task in image_tasks}).values_list('pk', 'name'))
    for task in image_tasks:
        for reference_id in task['request_data'].get('reference_image_ids', []):
            if resource_ids is None or reference_id in resource_ids:
                usage.setdefault(reference_id, {'id': task['agent_key'], 'title': f"{names.get(task['agent_key'], '居民')} · 战斗生图参考"})
    for agent in queryset.only('id', 'name', 'avatar', 'full_body_image', 'loadout_portrait', 'battle_appearance'):
        for image_url in (agent.avatar, agent.full_body_image, agent.loadout_portrait):
            resource_id = extract_resource_id_from_view_url(image_url)
            if not resource_id:
                continue
            if resource_ids is not None and resource_id not in resource_ids:
                continue
            usage.setdefault(resource_id, {'id': agent.id, 'title': agent.name})

        appearance = agent.battle_appearance or {}
        for key in ('source_asset_id', 'cutout_asset_id', 'head_asset_id', 'character_asset_id'):
            resource_id = appearance.get(key)
            if resource_id and (resource_ids is None or resource_id in resource_ids):
                usage.setdefault(resource_id, {'id': agent.id, 'title': f'{agent.name} · 战斗形象'})

    from system_settings.agent_world.social_models import Moment
    for moment in Moment.objects.filter(is_valid=True).only('images', 'actor_id', 'identity'):
        for resource_id in moment.images:
            if resource_ids is None or resource_id in resource_ids:
                usage.setdefault(resource_id, {'id': moment.actor_id, 'title': (moment.identity.get('name') or '参与者') + '的朋友圈'})
    from system_settings.agent_world.travel_models import AgentInventoryItem
    from system_settings.agent_world.item_catalog_icons import catalog_icon_usage_counts
    items = AgentInventoryItem.objects.exclude(icon_asset_id__isnull=True).exclude(icon_asset_id='')
    if resource_ids is not None:
        items = items.filter(icon_asset_id__in=resource_ids)
    for item in items.only('icon_asset_id', 'actor_id', 'actor_name'):
        usage.setdefault(item.icon_asset_id, {'id': item.actor_id, 'title': item.actor_name or '角色背包'})
    from system_settings.agent_world.market_models import MarketListing
    for listing in MarketListing.objects.filter(status='active', remaining_quantity__gt=0).only('item','seller_id','seller_name'):
        icon = listing.item.get('icon_asset_id')
        if icon and (resource_ids is None or icon in resource_ids):
            usage.setdefault(icon, {'id':listing.seller_id, 'title':listing.seller_name or '市场托管物品'})
    for resource_id in catalog_icon_usage_counts(resource_ids):
        usage.setdefault(resource_id, {'id': resource_id, 'title': 'Agent 物品图鉴'})
    return usage


def is_asset_used_by_inventory(resource_id):
    from system_settings.agent_world.travel_models import AgentInventoryItem
    from system_settings.agent_world.market_models import MarketListing
    return (AgentInventoryItem.objects.filter(icon_asset_id=resource_id).exists()
            or MarketListing.objects.filter(status='active', remaining_quantity__gt=0, item__icon_asset_id=resource_id).exists())


def is_asset_used_by_catalog_item(resource_id):
    from system_settings.agent_world.item_catalog_icons import is_catalog_item_icon_used
    return is_catalog_item_icon_used(resource_id)


def _safe_asset_file_path(relative_path):
    """Resolve the target boundary without following a final symlink when unlinking."""
    try:
        if not isinstance(relative_path, str) or not relative_path.strip():
            return None
        normalized = relative_path.replace('\\', '/')
        parts = PurePosixPath(normalized)
        if parts.is_absolute() or PureWindowsPath(relative_path).is_absolute() or '..' in parts.parts:
            return None
        configured_root = Path(settings.MEDIA_ROOT)
        if not configured_root.is_absolute():
            return None
        root = configured_root.resolve()
        project_root = Path(settings.BASE_DIR).resolve()
        if root in {Path(root.anchor), Path.home().resolve(), project_root}:
            return None
        path = root / relative_path
        resolved = path.resolve()
        if resolved == root or root not in resolved.parents:
            return None
        return path
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def delete_asset_physical_file(asset, *, resource_id=None):
    file_abs_path = _safe_asset_file_path(asset.file_path)
    if file_abs_path is None:
        logger.warning('Refusing unsafe resource cleanup path: resource_id=%s', resource_id or asset.pk)
        return
    try:
        from assets.models import Asset
        if Asset.objects.filter(file_path=asset.file_path).exists():
            return
        if os.path.exists(file_abs_path):
            os.remove(file_abs_path)
    except Exception:
        logger.exception('Failed to delete resource file: path=%s', asset.file_path)


def delete_asset_record_and_file(asset):
    from django.db import transaction
    # Recheck references and delete the locked row in one transaction. A later
    # database failure or outer rollback must never leave a live row without its
    # file, so physical cleanup waits for the outermost successful commit.
    with transaction.atomic():
        locked = type(asset).objects.select_for_update().filter(pk=asset.pk).first()
        if locked is None:
            return False
        if _safe_asset_file_path(locked.file_path) is None:
            logger.warning('Refusing unsafe resource deletion path: resource_id=%s', locked.pk)
            return False
        if is_asset_referenced(locked):
            return False
        resource_id = locked.pk
        locked.delete()
        transaction.on_commit(lambda target=locked, identity=resource_id: delete_asset_physical_file(target, resource_id=identity))
        return True


def is_asset_referenced(asset):
    """统一删除保护；不会改变资源读取权限。"""
    from django.db.models import Q
    from anthology.models import Book
    return (asset.is_linked or is_asset_used_by_image(asset.pk)
            or is_asset_used_by_article(asset.pk) or is_asset_used_by_agent(asset.pk)
            or is_asset_used_by_prompt(asset.pk)
            or is_asset_used_by_quant(asset.pk) or is_asset_used_by_diary(asset.pk)
            or Book.objects.filter(Q(asset=asset) | Q(cover_asset=asset), is_valid=True).exists())


def is_asset_used_by_quant(resource_id):
    """Historical references survive soft deletion so research evidence remains recoverable."""
    from quant.models import Attachment, MT4Attachment
    return (Attachment.objects.filter(asset_id=resource_id).exists()
            or MT4Attachment.objects.filter(asset_id=resource_id).exists())


def get_quant_resource_usage(resource_ids=None, *, owner=None):
    from quant.models import Attachment, MT4Attachment
    refs = Attachment.objects.all()
    if owner is not None:
        refs = refs.filter(entry__anthology__user_id=owner)
    if resource_ids is not None:
        refs = refs.filter(asset_id__in=resource_ids)
    usage = {}
    for asset_id, entry_id, title, coll_id in refs.order_by('created_at', 'pk').values_list(
        'asset_id', 'entry_id', 'entry__title', 'entry__anthology_id',
    ):
        usage.setdefault(asset_id, {'id': entry_id, 'title': title, 'collId': coll_id})
    mt4_refs = MT4Attachment.objects.all()
    if owner is not None:
        mt4_refs = mt4_refs.filter(expert__anthology__user_id=owner)
    if resource_ids is not None:
        mt4_refs = mt4_refs.filter(asset_id__in=resource_ids)
    for asset_id, expert_id, name, coll_id in mt4_refs.order_by('created_at', 'pk').values_list(
        'asset_id', 'expert_id', 'expert__name', 'expert__anthology_id',
    ):
        usage.setdefault(asset_id, {'id': expert_id, 'title': name, 'collId': coll_id})
    return usage


def is_asset_used_by_diary(resource_id, *, include_deleted=False):
    from django.db.models import Q
    from memos.diary_models import DiaryEntry
    entries = DiaryEntry.objects.filter(Q(cover_asset_id=resource_id) | Q(image_asset_ids__contains=[resource_id]))
    return entries.exists() if include_deleted else entries.filter(is_valid=True).exists()


def get_diary_resource_usage(resource_ids=None, *, owner=None):
    from memos.diary_models import DiaryEntry
    entries = DiaryEntry.objects.filter(is_valid=True)
    if owner is not None:
        entries = entries.filter(user_id=owner)
    wanted = set(resource_ids) if resource_ids is not None else None
    usage = {}
    for entry in entries.only('diary_id', 'title', 'cover_asset_id', 'image_asset_ids'):
        for asset_id in entry.image_asset_ids or ([entry.cover_asset_id] if entry.cover_asset_id else []):
            if wanted is None or asset_id in wanted:
                usage.setdefault(asset_id, {'id': entry.diary_id, 'title': entry.title})
    return usage

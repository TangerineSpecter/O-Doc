from django.db.models import Q

from article.models import Article, ArticleVersion
from assets.models import Asset
from utils.resource_assets import (
    RESOURCE_DOWNLOAD_PREFIX,
    delete_asset_record_and_file,
    extract_resource_ids_from_content,
    get_resource_view_url,
    is_asset_used_by_article,
    is_asset_used_by_diary,
)


def purge_video_note_images(article: Article) -> None:
    """Release the note's own body images within the permanent deletion transaction."""
    assets = Asset.objects.select_for_update().filter(
        pk__in=extract_resource_ids_from_content(article.content),
        linked_article=article,
        uploader=article.author,
        source_type='content',
        file_type='image',
        is_valid=True,
    ).order_by('pk')
    for asset in assets:
        asset.linked_article = None
        asset.is_linked = False
        asset.save(update_fields=['linked_article', 'is_linked'])

        # Other notes may still need the image after they are restored from trash or a version.
        used_by_other_note = is_asset_used_by_article(asset.pk, exclude_article_id=article.pk, include_deleted=True)
        used_by_other_version = ArticleVersion.objects.exclude(article=article).filter(
            Q(content__contains=get_resource_view_url(asset.pk))
            | Q(content__contains=f'{RESOURCE_DOWNLOAD_PREFIX}{asset.pk}'),
        ).exists()
        if not (used_by_other_note or used_by_other_version or is_asset_used_by_diary(asset.pk, include_deleted=True)):
            delete_asset_record_and_file(asset)

"""Legacy media serving; imported HTML archives must use authorized API routes."""
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.http import Http404
from django.db.models import Q
from django.views.static import serve
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny

from assets.image_compression import SUPPORTED_IMAGE_EXTENSIONS
from assets.models import Asset
from assets.resource_compression import COMPRESSED_IMAGE_DIR, compressed_path_prefix
from user.models import UserProfile
from utils.resource_assets import is_asset_used_by_diary, is_asset_used_by_image
from assets.views import can_read_asset, can_read_asset_via_article


@api_view(['GET'])
@permission_classes([AllowAny])
def serve_legacy_media(request, path):
    relative = PurePosixPath(path.replace('\\', '/'))
    parts = relative.parts
    root = Path(settings.MEDIA_ROOT).resolve()
    target = (root / str(relative)).resolve()
    if relative.is_absolute() or '..' in parts or root not in target.parents:
        raise Http404
    # Resolve aliases (including symlinks) before both authorization and serving.
    path = target.relative_to(root).as_posix()
    parts = PurePosixPath(path).parts
    if 'html_notes' in parts:
        raise Http404
    asset_paths = Q(file_path=path)
    eligible_original = target.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS
    avatar_path = parts[0] == 'avatars'
    if eligible_original and not avatar_path:
        asset_paths |= Q(file_path__startswith=compressed_path_prefix(path))
    # Read the original and replacement paths together so ACL checks survive the commit.
    assets = list(Asset.objects.filter(asset_paths).order_by('pk'))
    direct = [asset for asset in assets if asset.file_path == path]
    if path.lower().startswith(f'{COMPRESSED_IMAGE_DIR}/') and not direct:
        raise Http404
    if not assets and eligible_original:
        # Account avatars are the separately registered JPEG/PNG media.
        avatar_url = f'{settings.MEDIA_URL.rstrip("/")}/{path}'
        if not avatar_path or not UserProfile.objects.filter(avatar=avatar_url).exists():
            raise Http404
    matching = Asset.objects.filter(pk__in=[asset.pk for asset in assets])
    # Private research files always go through the authenticated resource API.
    if matching.filter(Q(source_type='quant') | Q(quant_references__isnull=False) | Q(mt4_references__isnull=False)).exists():
        raise Http404
    diary_assets = [asset for asset in assets if (
        asset.source_type == 'diary'
        or (is_asset_used_by_diary(asset.pk, include_deleted=True) and not is_asset_used_by_image(asset.pk))
    )]
    if diary_assets and not any(asset.is_valid and can_read_asset_via_article(request, asset) for asset in diary_assets):
        raise Http404
    related = matching.filter(
        Q(article_references__article__content_format='html')
        | Q(article_references__article__enforce_note_privacy=True)
    ).distinct()
    if related.exists():
        if any(a.article_references.filter(role__in=['source', 'preview']).exists() for a in related):
            raise Http404
        if not any(a.is_valid and can_read_asset(request, a) for a in related):
            raise Http404
    if assets and not direct:
        replacement = next((asset for asset in assets if asset.is_valid), None)
        if replacement is None:
            raise Http404
        replacement_path = (root / replacement.file_path).resolve()
        if root not in replacement_path.parents:
            raise Http404
        return serve(request, replacement_path.relative_to(root).as_posix(), document_root=root)
    return serve(request, path, document_root=settings.MEDIA_ROOT)

"""Replace an image resource while retaining its identity and references."""

import hashlib
import uuid
from pathlib import Path

from django.conf import settings
from django.db import transaction

from utils.resource_assets import _safe_asset_file_path, delete_asset_physical_file

from .image_compression import (
    COMPRESSION_KEY,
    MAX_IMAGE_BYTES,
    SUPPORTED_IMAGE_EXTENSIONS,
    compress_image,
    compression_status,
    webp_filename,
)
from .models import Asset


COMPRESSED_IMAGE_DIR = 'image/compressed'


def compressed_path_prefix(original_path: str) -> str:
    """Derive the legacy lookup key from the canonical original media path."""
    digest = hashlib.sha256(original_path.encode('utf-8')).hexdigest()
    return f'{COMPRESSED_IMAGE_DIR}/{digest}-'


def can_compress_asset(file_type, extension, metadata) -> bool:
    return (file_type == 'image' and (extension or '').lower() in SUPPORTED_IMAGE_EXTENSIONS
            and compression_status(metadata) is None)


def compress_resource(resource_id: str, owner: str) -> dict:
    new_path = None
    created = False
    try:
        with transaction.atomic():
            asset = Asset.objects.select_for_update().get(pk=resource_id, uploader=owner, is_valid=True)
            previous = compression_status(asset.metadata)
            if previous:
                return {'status': 'already_compressed', 'size': asset.file_size, 'compression': previous}
            if not can_compress_asset(asset.file_type, asset.file_extension, asset.metadata):
                return {'status': 'skipped', 'reason': '仅支持尚未压缩的静态 PNG 或 JPEG'}

            old_path = _safe_asset_file_path(asset.file_path)
            if old_path is None or not old_path.is_file():
                return {'status': 'skipped', 'reason': '原图文件不存在'}
            canonical_path = old_path.resolve().relative_to(Path(settings.MEDIA_ROOT).resolve())
            if canonical_path.parts[0].lower() == 'avatars' or canonical_path.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
                return {'status': 'skipped', 'reason': '该图片的旧存储路径不支持替换'}
            with old_path.open('rb') as source:
                original = source.read(MAX_IMAGE_BYTES + 1)
            if len(original) > MAX_IMAGE_BYTES:
                return {'status': 'skipped', 'reason': '原图超过 40 MB'}
            compressed = compress_image(original, preserve_pixels=asset.source_type in {'agent_art', 'item_icon'})
            if compressed is None:
                return {'status': 'skipped', 'reason': '图片格式不适用，或转换后体积未减少'}

            relative = f'{compressed_path_prefix(canonical_path.as_posix())}{uuid.uuid4().hex}.webp'
            new_path = _safe_asset_file_path(relative)
            if new_path is None:
                raise ValueError('Invalid resource output path')
            new_path.parent.mkdir(parents=True, exist_ok=True)
            with new_path.open('xb') as target:
                created = True
                target.write(compressed.content)
            old_asset = Asset(id=asset.pk, file_path=asset.file_path)
            asset.file_path = relative
            asset.original_name = webp_filename(asset.original_name or asset.name)
            asset.name = webp_filename(asset.name)
            asset.file_size = len(compressed.content)
            asset.file_extension = '.webp'
            asset.mime_type = 'image/webp'
            asset.file_hash = hashlib.md5(compressed.content).hexdigest()
            metadata = asset.metadata if isinstance(asset.metadata, dict) else {}
            asset.metadata = {**metadata, COMPRESSION_KEY: compressed.metadata()}
            asset.save(update_fields=['file_path', 'name', 'original_name', 'file_size', 'file_extension',
                                      'mime_type', 'file_hash', 'metadata', 'update_time'])
            transaction.on_commit(lambda: delete_asset_physical_file(old_asset))
    except Exception:
        if created:
            new_path.unlink(missing_ok=True)
        raise
    return {'status': 'compressed', 'size': asset.file_size, 'compression': compression_status(asset.metadata)}

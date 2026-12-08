"""Storage encoding for generated and user-selected images."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath

from PIL import Image, ImageOps

COMPRESSION_KEY = 'image_compression'
SUPPORTED_IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg'}
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
WEBP_QUALITY = 92


@dataclass(frozen=True)
class CompressedImage:
    content: bytes
    original_size: int
    lossless: bool

    def metadata(self) -> dict:
        return {
            'original_size': self.original_size,
            'mode': 'lossless' if self.lossless else 'quality92',
        }


def webp_filename(name: str) -> str:
    # Asset display and download names have a 255-character limit.
    return f'{PurePath(name).stem[:250] or "image"}.webp'


def compress_image(content: bytes, *, preserve_pixels: bool = False) -> CompressedImage | None:
    if len(content) > MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(BytesIO(content)) as source:
            if (source.format not in {'PNG', 'JPEG'} or getattr(source, 'is_animated', False)
                    or source.width * source.height > MAX_IMAGE_PIXELS
                    or source.mode not in {'RGB', 'RGBA', 'L', 'LA', 'P', '1'}):
                return None
            transparent = source.mode in {'RGBA', 'LA'} or 'transparency' in source.info
            lossless = preserve_pixels or transparent
            image = ImageOps.exif_transpose(source)
            # Keep a grayscale ICC profile valid by leaving those sources in their original format.
            if image.info.get('icc_profile') and image.mode in {'1', 'L', 'LA'}:
                return None
            image = image.convert('RGBA' if transparent else 'RGB')
            metadata = {key: image.info[key] for key in ('icc_profile', 'exif', 'xmp') if image.info.get(key)}
            with BytesIO() as output:
                image.save(output, 'WEBP', lossless=lossless, exact=lossless,
                           quality=100 if lossless else WEBP_QUALITY, method=6, **metadata)
                encoded = output.getvalue()
            if len(encoded) >= len(content):
                return None
            with Image.open(BytesIO(encoded)) as check:
                check.load()
                if check.format != 'WEBP' or check.size != image.size:
                    return None
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return CompressedImage(encoded, len(content), lossless)


def compression_status(metadata) -> dict | None:
    if not isinstance(metadata, dict):
        return None
    value = metadata.get(COMPRESSION_KEY)
    if not isinstance(value, dict):
        return None
    size = value.get('original_size')
    mode = value.get('mode')
    if type(size) is not int or size <= 0 or mode not in ('lossless', 'quality92'):
        return None
    return {'originalSize': size, 'mode': mode}

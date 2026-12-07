"""Compact monthly JSONL.gz cold-archive exporter for pruned historical process rows.

Writes retired process rows to `<ODOC_ARCHIVE_COLD_DIR or MEDIA_ROOT/archive_cold>/<domain>/<YYYY-MM>.jsonl.gz`
BEFORE database deletion. These files live outside WebDAV media manifests and database sync tracking,
so they add zero rows to PostgreSQL or SyncEntityState while preserving an inspectable on-disk archive.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import sys
from pathlib import Path

from django.conf import settings
from django.core import serializers
from django.utils import timezone

from utils.sync_datetime import SyncJSONEncoder
from ..life_time import local_time

logger = logging.getLogger(__name__)

COLD_EXPORT_ENV = 'ODOC_ARCHIVE_COLD_EXPORT'
COLD_DIR_ENV = 'ODOC_ARCHIVE_COLD_DIR'
DISABLED_VALUES = frozenset({'0', 'false', 'no', 'off'})


def _is_test_process() -> bool:
    argv = ' '.join(sys.argv[:3]).lower()
    return 'test' in argv or 'pytest' in argv or 'unittest' in argv


def cold_export_enabled() -> bool:
    raw = os.getenv(COLD_EXPORT_ENV, '').strip().lower()
    if raw:
        return raw not in DISABLED_VALUES
    # Default ON in production; default OFF in automated test runs unless explicitly configured.
    if _is_test_process() and not os.getenv(COLD_DIR_ENV, '').strip():
        return False
    return True


def cold_archive_root() -> Path:
    custom = os.getenv(COLD_DIR_ENV, '').strip()
    if custom:
        return Path(custom)
    media_root = getattr(settings, 'MEDIA_ROOT', '') or '/tmp/odoc-media'
    return Path(str(media_root)) / 'archive_cold'


def export_rows_to_cold_archive(
    domain: str,
    model,
    pks,
    *,
    chunk_size: int = 2000,
    now=None,
    force: bool = False,
) -> int:
    """Append serialized rows for `pks` to `<root>/<domain>/<YYYY-MM>.jsonl.gz`."""
    if not force and not cold_export_enabled():
        return 0
    ordered = sorted({str(pk) for pk in pks if pk is not None and str(pk) != ''})
    if not ordered:
        return 0

    safe_domain = ''.join(ch if ch.isalnum() or ch in ('-', '_') else '_' for ch in str(domain or 'misc')) or 'misc'
    month_tag = local_time(now or timezone.now()).strftime('%Y-%m')
    target_dir = cold_archive_root() / safe_domain
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = target_dir / f'{month_tag}.jsonl.gz'

    pk_field = model._meta.pk.attname
    exported = 0
    try:
        with gzip.open(target_file, 'ab', compresslevel=6) as gz:
            for start in range(0, len(ordered), chunk_size):
                chunk = ordered[start:start + chunk_size]
                qs = model.objects.filter(**{f'{pk_field}__in': chunk}).order_by(pk_field)
                payload = json.loads(serializers.serialize('json', qs, cls=SyncJSONEncoder))
                if not payload:
                    continue
                lines = ''.join(
                    json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n'
                    for item in payload
                )
                gz.write(lines.encode('utf-8'))
                exported += len(payload)
    except OSError as exc:
        logger.warning('写入冷归档文件失败（不影响数据库归档）%s: %s', target_file, exc)
        return 0
    return exported

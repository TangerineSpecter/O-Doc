import json
"""Device-local inputs and intermediates, deliberately outside synced media."""
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from django.conf import settings


MAX_BYTES = int(os.getenv('ODOC_VIDEO_MAX_MIB', '4096')) * 1024**2
STAGING_BYTES = int(os.getenv('ODOC_VIDEO_STAGING_MIB', '8192')) * 1024**2
CHUNK_BYTES = 8 * 1024**2
MAX_DURATION = 3 * 60 * 60


class VideoError(Exception):
    """An actionable message suitable for a job owner."""


class UploadNeeded(VideoError):
    pass


def validate_runtime_root(path: str | Path) -> Path:
    if not str(path).strip() or not Path(path).is_absolute():
        raise VideoError('视频临时目录必须是非空的绝对路径')
    root = Path(path).resolve()
    protected = [Path(settings.BASE_DIR).resolve(), Path.home().resolve(),
                 Path(settings.MEDIA_ROOT).resolve(), Path(tempfile.gettempdir()).resolve()]
    if any(root == item or root in item.parents for item in protected):
        raise VideoError('视频临时目录不能指向项目、用户、媒体或系统临时根目录及其上级')
    if root.is_relative_to(Path(settings.MEDIA_ROOT).resolve()):
        raise VideoError('视频临时目录必须位于媒体同步目录之外')
    return root


def runtime_root() -> Path:
    root = validate_runtime_root(os.environ.get('ODOC_VIDEO_ROOT', settings.BASE_DIR / 'runtime/video_notes'))
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def job_directory(root: Path, job_id: uuid.UUID, *, create: bool = False) -> Path:
    root = validate_runtime_root(root)
    directory = root / str(uuid.UUID(str(job_id)))
    if directory.is_symlink() or directory.resolve().parent != root:
        raise VideoError('视频任务目录超出允许的临时目录范围')
    if create:
        directory.mkdir(exist_ok=True, mode=0o700)
    return directory


EXPIRED_REVIEW = '章节任务已过期，请从原笔记重新发起'


def scope(root, job):
    try:
        spec = json.loads((job_directory(root, job.pk) / 'scope.json').read_text())
        if spec['article'] == job.article_id:
            return spec
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise VideoError(EXPIRED_REVIEW)


def review_expired(job):
    if job.state == 'expired':
        return True
    if not job.article_id or job.state not in {'failed', 'awaiting_upload', 'review'}:
        return False
    try:
        scope(runtime_root(), job)
    except VideoError:
        return True
    return False


def remove_job_directory(root: Path, job_id: uuid.UUID) -> None:
    shutil.rmtree(job_directory(root, job_id), ignore_errors=True)


def check_space(path, needed):
    if shutil.disk_usage(path).free < needed + 256 * 1024**2:
        raise VideoError('处理设备磁盘空间不足，请释放空间后重试')


def store_upload(directory, upload, offset=0, total=None, digest='', session='') -> bool:
    """Append sequential chunks. A replay is accepted only if its bytes match."""
    import hashlib
    from filelock import FileLock, Timeout

    root = directory.parent
    total = upload.size if total is None else total
    if not 0 < total <= MAX_BYTES or not 0 <= offset < total or not 0 < upload.size <= total - offset:
        raise VideoError('上传范围不正确')
    if offset % CHUNK_BYTES or (offset + upload.size < total and upload.size != CHUNK_BYTES):
        raise VideoError('视频分块大小不正确')
    if total > CHUNK_BYTES and not session:
        raise VideoError('分块上传缺少会话标识，请重新选择视频')
    if session:
        session = str(uuid.UUID(str(session)))
    body = upload.read()
    if len(body) != upload.size or (digest and hashlib.sha256(body).hexdigest() != digest):
        raise VideoError('视频分块校验失败')
    tmp = directory / 'upload.tmp'
    try:
        with FileLock(root / 'upload.lock', timeout=4):
            if tmp.is_symlink():
                raise VideoError('临时文件路径异常')
            manifest = directory / 'upload.meta'
            identity = f'{total}/{session}'
            if manifest.is_symlink() or (offset and (not manifest.is_file() or manifest.read_text() != identity)):
                raise VideoError('上传会话已变更，请重新选择视频')
            size = tmp.stat().st_size if tmp.exists() else 0
            same_upload = manifest.exists() and manifest.read_text() == identity
            if same_upload and offset < size:
                with tmp.open('rb') as stream:
                    stream.seek(offset)
                    if stream.read(len(body)) == body:
                        return False
                raise VideoError('分块内容不一致，请从头上传')
            if offset and size != offset:
                raise VideoError('分块不连续，请从头上传')
            staged = 0
            for pattern in ('*/upload', '*/upload.tmp'):
                for path in root.glob(pattern):
                    if path != tmp:
                        try:
                            staged += path.stat().st_size
                        except FileNotFoundError:
                            continue
            if staged + total > STAGING_BYTES:
                raise VideoError('待处理视频超过本机存储配额')
            check_space(directory, total - offset + MAX_DURATION * 32000)
            if not offset:
                tmp.unlink(missing_ok=True)
                manifest.write_text(identity)
            with tmp.open('ab' if offset else 'wb') as out:
                out.write(body)
            if tmp.stat().st_size != total:
                return False
            (directory / 'preview.json').unlink(missing_ok=True)
            tmp.replace(directory / 'upload')
            manifest.unlink(missing_ok=True)
            return True
    except Timeout:
        raise VideoError('本机正在接收其他文件，请稍后重试') from None

import uuid
from pathlib import Path

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from anthology.models import Anthology
from utils.drf_utils import get_current_user_identifier
from utils.response_utils import success_result, valid_result
from .models import VideoNoteJob
from .sources import share_url
from .storage import (CHUNK_BYTES, EXPIRED_REVIEW, MAX_BYTES, VideoError, job_directory, review_expired,
                      runtime_root, scope, store_upload)


def owned_collection(owner, coll_id):
    return get_object_or_404(Anthology, coll_id=coll_id, user_id=owner, type='article', is_valid=True)


def project(job):
    data = {key: getattr(job, key) for key in ('id', 'state', 'stage', 'title', 'message', 'source_url',
                                              'article_id', 'created_at')}
    if review_expired(job):
        data.update(state='expired', stage=EXPIRED_REVIEW, message='')
    return data


class JobsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        owner = get_current_user_identifier(request)
        coll = owned_collection(owner, request.query_params.get('coll_id'))
        jobs = VideoNoteJob.objects.filter(owner=owner, coll_id=coll.pk).order_by('-created_at')[:50]
        return success_result([project(job) for job in jobs])

    def post(self, request):
        owner = get_current_user_identifier(request)
        coll = owned_collection(owner, request.data.get('coll_id'))
        try:
            url = share_url(request.data.get('share_text', ''))
            request_id = uuid.UUID(str(request.data.get('request_id')))
        except (VideoError, ValueError) as exc:
            return valid_result(str(exc) if isinstance(exc, VideoError) else '请求标识无效', status=400)
        with transaction.atomic():
            Anthology.objects.select_for_update().get(pk=coll.pk)
            job, _ = VideoNoteJob.objects.get_or_create(owner=owner, request_id=request_id,
                                                       defaults={'source_url': url, 'coll_id': coll.pk})
            if job.coll_id != coll.pk or job.source_url != url:
                return valid_result('请求标识已用于其他视频', status=409)
        return success_result(project(job))


class JobActionView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, job_id, action):
        owner = get_current_user_identifier(request)
        job = get_object_or_404(VideoNoteJob.objects.select_for_update(), pk=job_id, owner=owner)
        owned_collection(owner, job.coll_id)
        if review_expired(job):
            return valid_result(EXPIRED_REVIEW, status=409)
        if job.state not in {'failed', 'awaiting_upload'}:
            return valid_result('当前任务不能执行此操作', status=409)
        if action == 'retry' and (job_directory(runtime_root(), job.pk) / 'upload.tmp').exists():
            return valid_result('视频还没有上传完，请重新选择文件上传', status=409)
        if action == 'upload':
            if int(request.META.get('CONTENT_LENGTH') or 0) > CHUNK_BYTES + 1024**2:
                return valid_result('请使用 8 MiB 分块上传', status=413)
            file = request.FILES.get('file')
            if not file or not 0 < file.size <= CHUNK_BYTES:
                return valid_result('视频分块过大或为空', status=400)
            try:
                directory = job_directory(runtime_root(), job.pk, create=True)
                total = int(request.data.get('total', file.size))
                if total > MAX_BYTES:
                    return valid_result(f'视频超过 {MAX_BYTES // 1024**2} MiB 上限', status=413)
                if not store_upload(directory, file, int(request.data.get('offset', 0)), total,
                                    request.data.get('digest', ''), request.data.get('session', '')):
                    job.stage = '接收视频中'
                    job.save(update_fields=['stage', 'updated_at'])
                    return success_result(project(job))
            except (TypeError, ValueError):
                return valid_result('视频分块参数无效', status=400)
            except VideoError as exc:
                return valid_result(str(exc), status=409)
            if not job.title:
                job.title = Path(file.name).stem[:240] or '视频笔记'
        job.state, job.stage, job.message = 'queued', '等待处理', ''
        job.save()
        return success_result(project(job))


class TranscriptView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, article_id):
        from article.models import Article
        from .models import VideoTranscript
        from .timeline import page, valid

        owner = get_current_user_identifier(request)
        article = get_object_or_404(Article, pk=article_id, author=owner, creation_source='video_note', is_valid=True)
        owned_collection(owner, article.coll_id)
        data = VideoTranscript.objects.filter(article=article).values_list('timeline', flat=True).first()
        if data is not None and not valid(data, owner):
            return valid_result('字幕索引未能通过校验，请检查同步状态', status=409)
        query = request.query_params.get('q', '').strip()
        try:
            offset = int(request.query_params.get('offset', 0))
            chapter = int(request.query_params['chapter']) if 'chapter' in request.query_params else None
            if not 0 <= offset <= 10000000 or len(query) > 120 or (chapter is not None and
                    (not data or chapter not in {i for i, _ in data['chapters']})):
                raise ValueError
        except ValueError:
            return valid_result('无效的章节、搜索词或页码', status=400)
        response = success_result(page(data, query, offset, chapter) if data else
                                  {'source': '', 'rows': [], 'chapters': [], 'total': 0})
        response['Cache-Control'] = 'private, no-store'
        return response


class PreviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, job_id):
        import json
        owner = get_current_user_identifier(request)
        job = get_object_or_404(VideoNoteJob, pk=job_id, owner=owner)
        owned_collection(owner, job.coll_id)
        if review_expired(job):
            return valid_result(EXPIRED_REVIEW, status=410)
        path = job_directory(runtime_root(), job.pk) / 'preview.json'
        try:
            data = json.loads(path.read_text()) if not path.is_symlink() else {}
        except FileNotFoundError:
            data = {}
        extra = {}
        if job.state == 'review':
            from .repairs import revision, target
            article = target(job)
            extra = {'revision': revision(article), 'changed': revision(article) != scope(runtime_root(), job)['base'],
                     'pictures': data.get('pictures', 0), 'original': article.content}
        response = success_result({'stage': job.stage, 'content': data.get('content', ''), **extra})
        response['Cache-Control'] = 'private, no-store'
        return response

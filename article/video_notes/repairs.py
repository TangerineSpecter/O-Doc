"""Chapter proposals remain on the worker until the owner explicitly appends them."""
import json
import shutil
import uuid

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from article.models import Article
from utils.drf_utils import get_current_user_identifier
from utils.response_utils import success_result, valid_result
from .checkpoints import digest, save
from .frames import Frame
from .models import VideoNoteJob, VideoTranscript
from .sources import normalize
from .storage import VideoError, job_directory, runtime_root
from .timeline import valid
from .views import owned_collection, project
from .writing import render


def revision(article):
    return digest([article.title, article.content])


def target(job):
    return get_object_or_404(Article, pk=job.article_id, author=job.owner, is_valid=True,
                             coll_id=job.coll_id, creation_source='video_note')


class ChapterReviewView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, article_id):
        owner = get_current_user_identifier(request)
        article = get_object_or_404(Article, pk=article_id, author=owner, creation_source='video_note', is_valid=True)
        owned_collection(owner, article.coll_id)
        data = get_object_or_404(VideoTranscript, article=article).timeline
        if not valid(data, owner):
            return valid_result('字幕索引校验失败', status=409)
        start = request.data.get('chapter')
        chapters = dict(data['chapters'])
        if type(start) is not int or start not in chapters:
            return valid_result('请选择有效章节', status=400)
        try:
            source = normalize(data['source'])
            key = uuid.UUID(str(request.data.get('request_id')))
        except (VideoError, ValueError):
            return valid_result('请求标识无效', status=400)
        job, created = VideoNoteJob.objects.get_or_create(owner=owner, request_id=key, defaults={
            'article_id': article.pk, 'coll_id': article.coll_id, 'source_url': source,
            'title': ('复核 · ' + chapters[start])[:240]})
        if job.article_id != article.pk:
            return valid_result('请求标识已使用', status=409)
        if created:
            end = next((i for i in chapters if i > start), None)
            folder = job_directory(runtime_root(), job.pk, create=True)
            save(folder / 'scope.json', {'article': article.pk, 'base': revision(article),
                 'start': data['rows'][start][0] / 1000 if start else 0,
                 'end': data['rows'][end][0] / 1000 if end else None})
        return success_result(project(job))


def propose(folder, job, result):
    _, source, summary, notes, segments, frames, warning = result
    pictures = []
    for i, frame in enumerate(frames.values()):
        shutil.copyfile(frame.path, folder / f'proposal-{i}.jpg')
        pictures.append([frame.second, frame.title, frame.caption])
    save(folder / 'proposal.json', [source, summary, notes, segments, pictures, warning])
    preview = render(source, summary, notes, segments, [(f, '') for f in frames.values()])
    save(folder / 'preview.json', {'content': preview, 'pictures': len(pictures)})
    VideoNoteJob.objects.filter(pk=job.pk, state='running').update(
        state='review', stage='待确认追加', message=warning)


class ApplyReviewView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, job_id):
        from .jobs import publish
        owner = get_current_user_identifier(request)
        job = get_object_or_404(VideoNoteJob, pk=job_id, owner=owner, state='review')
        owned_collection(owner, job.coll_id)
        target(job)
        root = runtime_root()
        folder = job_directory(root, job.pk)
        try:
            source, summary, notes, segments, pictures, warning = json.loads((folder / 'proposal.json').read_text())
            frames = {i: Frame(folder / f'proposal-{i}.jpg', *row) for i, row in enumerate(pictures)}
            publish(job, (job.title, source, summary, notes, segments, frames, warning),
                    expected=request.data.get('revision', ''))
        except (OSError, ValueError, VideoError):
            return valid_result('原文已更改或补充稿已失效，请刷新预览后再确认', status=409)
        job.refresh_from_db()
        return success_result(project(job))


class ProposalImageView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, job_id, index):
        from django.http import FileResponse, Http404
        owner = get_current_user_identifier(request)
        job = get_object_or_404(VideoNoteJob, pk=job_id, owner=owner, state='review')
        owned_collection(owner, job.coll_id)
        target(job)
        folder = job_directory(runtime_root(), job.pk)
        path = folder / f'proposal-{index}.jpg'
        if path.is_symlink() or not path.is_file():
            raise Http404
        response = FileResponse(path.open('rb'), content_type='image/jpeg')
        response['Cache-Control'] = 'private, no-store'
        return response

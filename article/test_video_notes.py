import json
import shutil
import subprocess
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import serializers
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from anthology.models import Anthology
from article.models import Article
from article.video_notes.frames import Frame, reading_cues, choose_frames, sample_times
from article.video_notes.jobs import clean_expired, process, publish
from article.video_notes.models import VideoNoteJob, VideoTranscript
from article.video_notes.sources import normalize, share_url
from article.video_notes.storage import UploadNeeded, VideoError, job_directory, remove_job_directory, runtime_root
from article.video_notes.transcript import platform_segments
from article.video_notes.writing import render, write_note
from assets.models import Asset
from utils.sync_manager import SyncManager
from system_settings.models import SyncEntityState
from system_settings.tests import MemoryStorageClient


URL = 'https://www.bilibili.com/video/BV12P411t7PQ/?p=8'


class VideoMaterialTests(SimpleTestCase):
    def test_two_hour_transcript_budget_restart_and_review(self):
        from article.video_notes.checkpoints import Checkpoints
        from article.video_notes.budget import capacity, size
        from article.video_notes.writing import STRUCTURE
        from article.video_notes.study import REVIEW
        rows = [[t, t+5, '中文课程案例。' * 10] for t in range(0, 7200, 5)]
        rows[-1][2] = '更正，不能直接相加。'
        consumed = []

        def generate(prompt, material):
            self.assertLess(size(material) + len(prompt.encode()) + 80, capacity())
            if prompt == STRUCTURE:
                batch = material['segments']
                consumed.extend(i for i, _ in batch)
                return {'overview': '摘要', 'sections': [{'segment': batch[0][0], 'heading': '案例', 'body': batch[-1][1]}]}
            if prompt == REVIEW:
                return {'additions': [], 'uncertain': [], 'checked': [i for i, _ in material[0]]}
            return {'overview': '全片速览'}

        with tempfile.TemporaryDirectory() as root, patch.dict('os.environ', ODOC_VIDEO_CONTEXT_TOKENS='8192'), \
                patch('article.video_notes.writing.AIService.get_default_client_config', return_value={}), \
                patch('article.video_notes.writing.completion', side_effect=generate) as model:
            for _ in range(2):
                issues = []
                _, notes = write_note(rows, lambda *_: None, cache=Checkpoints(Path(root), URL, []),
                                      preview=lambda *_: None, issues=issues)
                self.assertEqual(issues, [])
                self.assertIn('更正', notes[-1]['body'])
                self.assertGreater(len(notes), 15)
                self.assertEqual(consumed, list(range(len(rows))))
                model.reset_mock()
                model.side_effect = AssertionError('checkpoint missed')

    @skipUnless(shutil.which('ffmpeg'), 'requires FFmpeg')
    def test_two_hour_silent_scene_scan_finds_last_change(self):
        from article.video_notes.scenes import scan
        from article.video_notes.checkpoints import Checkpoints
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            video = work / 'slides.mp4'
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                            'color=black:s=320x180:r=2', '-vf',
                            "drawbox=x=90:y=80:w=20:h=12:color=white:t=fill:enable='gte(t,7195)'",
                            '-t', '7200', '-c:v', 'mpeg4', str(video)], check=True)
            issues = []
            times = scan(video, 7200, Checkpoints(work, URL, [video]), lambda *_: None, issues)
            self.assertEqual(issues, [])
            self.assertIn(7195, times)

    def test_truncated_response_bisects_and_review_appends_additions_without_body_noise(self):
        from article.video_notes.study import extract, review_batch
        from article.video_notes.writing import sections
        from utils.bounded_completion import AIOutputTruncated

        def complete(prompt, material):
            rows = material['segments']
            if len(rows) > 1:
                raise AIOutputTruncated('length')
            return {'sections': [{'segment': rows[0][0], 'heading': '步骤', 'body': rows[0][1]}]}

        batch = [[0, '前半段'], [1, '后半段']]
        _, notes = extract(complete, '', {'segments': batch}, sections)
        self.assertEqual([n['body'] for n in notes], ['前半段', '后半段'])
        gaps = []
        review_batch(
            lambda *_: {'additions': [{'segment': 1, 'label': '补充前提', 'detail': '需显存 8GB'}]},
            batch, notes, gaps,
        )
        self.assertEqual(gaps, [])
        self.assertIn(('补充前提', '需显存 8GB'), notes[1]['items'])

    def test_verified_selection_keeps_primary_on_audit_timeout(self):
        from article.video_notes.frames import verified_selection
        photo = [(None, None, 10)]
        trial = {'frame': 1, 'title': '参数', 'caption': '设置参数'}
        with patch('article.video_notes.frames.review', side_effect=[
            trial.copy(), {'frame': 1, 'title': '参数', 'caption': '设置阈值，单位 `ms`'},
            trial.copy(), TimeoutError(),
        ]):
            result = verified_selection(photo, '参数', '演示', '', 1)
            self.assertEqual(result['caption'], '设置阈值，单位 `ms`')
            fallback = verified_selection(photo, '参数', '演示', '', 1)
            self.assertEqual(fallback['caption'], '设置参数')
            self.assertFalse(fallback.get('uncertain'))

    def test_rejected_frame_never_falls_back_to_initial_selection(self):
        from article.video_notes.checkpoints import Checkpoints
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            photo = directory / 'frame.jpg'
            photo.write_bytes(b'photo')
            with patch('article.video_notes.frames.candidates', return_value=[(photo, 1, 0)]), \
                    patch('article.video_notes.frames.AIService.get_default_image_client_config',
                          return_value={'model_id': 1}), \
                    patch('article.video_notes.frames.review', side_effect=[
                        {'frame': 1, 'caption': '初选'}, {'frame': 0, 'uncertain': True}]):
                frames, _ = choose_frames(None, directory, [{'segment': 0, 'heading': '示例', 'body': '正文'}],
                                          [[0, 3, '示例']], 3, cache=Checkpoints(directory, URL, []))
            self.assertFalse(frames)
            self.assertFalse(photo.exists())

    def test_gap_transcription_uses_absolute_time_and_keeps_platform_words(self):
        from article.video_notes.audio_windows import fill_audio
        from article.video_notes.checkpoints import Checkpoints
        with tempfile.TemporaryDirectory() as root, patch('article.video_notes.audio_windows.subprocess.run'), \
                patch('article.video_notes.audio_windows.wave.open') as wav, \
                patch('article.video_notes.audio_windows.transcribe', side_effect=[
                    [[598, 599, '重复'], [600, 601, '跨界']], [[3, 4, '跨界'], [15, 16, '补齐']]]):
            stream = wav.return_value.__enter__.return_value
            stream.getnframes.return_value, stream.getframerate.return_value = 603, 1
            rows, gaps = fill_audio(None, Path(root), 700, [[598, 599, '平台']],
                                    Checkpoints(Path(root), URL, []), lambda *_: None)
            self.assertEqual(gaps, [])
            self.assertEqual(rows, [[598, 599, '平台'], [600, 601, '跨界'], [612, 613, '补齐']])

    def test_runtime_root_rejects_unsafe_paths_before_creating_anything(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            with override_settings(BASE_DIR=base / 'project', MEDIA_ROOT=base / 'media'), \
                 patch('article.video_notes.storage.Path.home', return_value=base / 'user'), \
                 patch.object(Path, 'mkdir') as mkdir:
                unsafe = ['', '  ', '.', 'relative/video_notes', str(base), str(base / 'project'),
                          str(base / 'user'), str(base / 'media'), str(base / 'media' / 'video_notes')]
                for path in unsafe:
                    with self.subTest(path=path), patch.dict('os.environ', ODOC_VIDEO_ROOT=path), self.assertRaises(VideoError):
                        runtime_root()
                mkdir.assert_not_called()
            with override_settings(BASE_DIR=base / 'project', MEDIA_ROOT=base / 'media'), \
                 patch.dict('os.environ', ODOC_VIDEO_ROOT=str(base / 'video_notes')):
                self.assertEqual(runtime_root(), base / 'video_notes')

    def test_canonical_part_and_platform_scope(self):
        self.assertEqual(share_url('分享 ' + URL + '&t=60 复制'), URL)
        self.assertEqual(share_url(r'4.82 复制打开抖音，看看【第一财经的作品】# 媒体原创 '
                                   r'DeepSeek正式对网页端、App... https\://v.douyin.com/Nynl27w0Ze0/ '
                                   'i@c.AG :5pm EUY:/ 07/05'), 'https://v.douyin.com/Nynl27w0Ze0/')
        self.assertTrue(normalize(URL.split('?')[0]).endswith('?p=1'))
        for url in ('https://www.bilibili.com.example/video/BV12P411t7PQ', 'https://v.douyin.com@localhost/example',
                    'https://www.douyin.com/user/123', 'https://b23.tv:8000/test'):
            with self.assertRaises(VideoError):
                normalize(url)

    def test_timestamps_and_no_danmaku(self):
        srt = '1\n00:03:01,280 --> 00:03:03,980\n点击参数设置'
        rows = platform_segments({'subtitles': {'danmaku': [{'ext': 'srt', 'data': srt}],
                                               'zh-CN': [{'ext': 'srt', 'data': srt}]}}, URL)
        self.assertEqual(rows, [[181.28, 183.98, '点击参数设置']])
        with patch('article.video_notes.writing.completion', return_value={
            'overview': '速读', 'sections': [{'segment': 0, 'heading': '步骤', 'body': '设置参数'}]}):
            overview, notes = write_note(rows, lambda stage: None)
        self.assertIn('[03:01](' + URL + '&t=181)', render(URL, overview, notes, rows, {}))

    def test_long_transcript_keeps_last_segment_when_synthesis_omits_it(self):
        chunks = [[5, 7, '前' * 6000], [602, 607, '后' * 6000]]
        replies = [
            {'sections': [{'segment': 0, 'heading': '准备', 'body': '选择输入'}]},
            {'sections': [{'segment': 1, 'heading': '结果', 'body': '末段检查总计'}]},
            {'overview': '整理结果', 'groups': [{'heading': '准备', 'ids': [0]}]},
        ]
        with patch('article.video_notes.writing.completion', side_effect=replies):
            overview, notes = write_note(chunks, lambda stage: None)
        content = render(URL, overview, notes, chunks, {})
        self.assertIn('末段检查总计', content)
        self.assertIn('&t=602', content)

    def test_layout_and_visual_anchor_are_independent_of_playback(self):
        segments = [[7, 11, '介绍'], [14, 17, '演示']]
        rows = [{'label': '输入', 'detail': '甲|乙'}, {'label': '输出', 'detail': '结果'}]
        reply = {'overview': '结论', 'sections': [
            {'segment': 0, 'heading': '对照', 'body': '差异', 'layout': 'compare', 'items': rows,
             'moments': [{'segment': 1, 'title': '结果', 'detail': '查看结果'}]},
            {'segment': 1, 'heading': '操作', 'body': '过程', 'layout': 'steps', 'items': rows,
             'moments': [{'segment': 900, 'title': '噪声', 'detail': '无效'}]},
        ]}
        with patch('article.video_notes.writing.completion', return_value=reply):
            overview, notes = write_note(segments, lambda _: None)
        content = render(URL, overview, notes, segments, {})
        self.assertIn('| 输入 | 输出 |', content)
        self.assertIn(r'甲\|乙', content)
        self.assertIn('2. **输出**', content)
        self.assertIn('&t=7', content)
        self.assertEqual(notes[1]['moments'], [])
        self.assertEqual(notes[0]['moments'][0][0], 1)
        with patch('article.video_notes.frames.AIService.get_default_image_client_config', return_value={'model_id': 1}), \
             patch('article.video_notes.frames.candidates', return_value=[]) as extract:
            frames, warning = choose_frames(None, None, notes, segments, 17)
            self.assertFalse(frames)
            self.assertIn('文字笔记', warning)
            extract.assert_any_call(None, None, 1, 14, 17, 17, [])

    def test_short_video_groups_fragments_without_losing_details(self):
        segments = [[i, i + 1, str(i)] for i in range(4)]
        rows = [{'segment': i, 'heading': str(i), 'body': f'事实{i}',
                 'items': [{'label': '例子', 'detail': f'样本{i}'}]} for i in range(4)]
        with patch('article.video_notes.writing.completion', side_effect=[
            {'sections': rows}, {'overview': '结果', 'groups': [{'heading': '案例', 'ids': [1, 0, 2, 3]}]}
        ]):
            overview, notes = write_note(segments, lambda _: None)
        self.assertEqual(len(notes), 1)
        content = render(URL, overview, notes, segments, {})
        self.assertIn('&t=0', content)
        for i in range(4):
            self.assertIn(f'样本{i}', content)
        self.assertEqual([cue[0] for cue in reading_cues(notes, segments, 4)], [0, 1, 2, 3])

    def test_short_visual_cue_keeps_a_sample_before_delayed_results(self):
        times = sample_times(10, 11, 20)
        self.assertIn(10.5, times)
        self.assertTrue(any(11 < t < 13.5 for t in times))
        self.assertTrue(all(10 <= t < 10.7 for t in sample_times(10, 11, 10.7)))
        self.assertEqual(sample_times(10, 11, 10), [])

    def test_single_topic_can_produce_multiple_timed_slides(self):
        segments = [[i * 10, i * 10 + 5, str(i)] for i in range(6)]
        notes = [{'segment': 0, 'heading': '示例', 'body': '摘要',
                  'moments': [(i, f'片段{i}', '说明') for i in range(6)]}]
        self.assertEqual([c[0] for c in reading_cues(notes, segments, 4)[:4]], [0, 2, 3, 5])
        def extract(video, work, index, start, end, boundary, seen):
            return [(Path('unused'), index, start + 2)]
        with patch('article.video_notes.frames.AIService.get_default_image_client_config', return_value={'model_id': 1}), \
             patch('article.video_notes.frames.candidates', side_effect=extract), \
             patch('article.video_notes.frames.review', side_effect=[
                 {'frame': 0}, {'frame': 1, 'caption': '实测结果'}, ValueError(), {'frame': 1}, {'frame': 1}]):
            selected, warning = choose_frames(None, None, notes, segments, 60)
        self.assertIn('未经识图', warning)
        self.assertEqual(len(selected), 4)
        content = render(URL, '简介', notes, segments, [(frame, f'/img/{i}') for i, frame in selected.items()])
        self.assertEqual(content.count('!['), 4)
        self.assertIn('## 图文精读', content)
        self.assertNotIn('&t=2)', content)
        self.assertIn('实测结果', content)
        self.assertLess(content.index('&t=12)'), content.index('&t=22)'))
        self.assertIn('&t=52)', content)

    @skipUnless(shutil.which('ffmpeg'), 'requires FFmpeg')
    def test_static_slide_without_scene_change_can_be_selected_only_once(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            video = work / 'static.mp4'
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                            'smptebars=size=480x320:rate=2', '-t', '3', '-c:v', 'mpeg4', str(video)], check=True)
            notes = [{'heading': '图示', 'body': '观察色带', 'segment': 0}] * 2
            with patch('article.video_notes.frames.AIService.get_default_image_client_config',
                       return_value={'model_id': 1}), patch('article.video_notes.frames.AIService.chat_completion_messages',
                                                           return_value='{"frame":1}') as vision:
                selected, warning = choose_frames(video, work, notes, [[0, 2, '介绍图示']], 3)
            self.assertEqual(warning, '')
            self.assertEqual(list(selected), [0])
            self.assertTrue(selected[0].path.is_file())
            vision.assert_called_once()

    def test_unbound_model_time_rejected(self):
        with patch('article.video_notes.writing.completion', return_value={
            'overview': '速读', 'sections': [{'heading': '内容', 'segment': 600, 'body': '正文'}]}), self.assertRaises(VideoError):
            write_note([[0, 1, '你好']], lambda s: None)

    def test_rich_markdown_blocks_and_sanitization_without_body_warnings(self):
        from article.video_notes.frames import frame_budget
        segments = [[0, 15, '介绍架构'], [15, 40, '终端演示'], [40, 68, '评测对比']]
        reply = {
            'overview': '一句话核心结论，支持 `Marlin-2B` 本地运行。',
            'highlights': [{'label': '协议', 'detail': '采用 `Apache 2.0` 协议'}],
            'sections': [
                {
                    'segment': 0, 'kind': 'concept', 'heading': '架构流程',
                    'body': '第一段说明原理。\n\n第二段包含公式 $E=mc^2$ 以及 <script>alert(1)</script> 和 ![bad](https://evil.test/x.png) 与 [外链](https://evil.test)。',
                    'mermaid': 'flowchart LR\n  A[视频] --> B[密集字幕]',
                },
                {
                    'segment': 1, 'kind': 'practice', 'heading': '终端调用',
                    'body': '两行即可调用。',
                    'code': {'language': 'py', 'content': 'marlin.caption("video.mp4")\nmarlin.find("video.mp4", "红衣")', 'caption': '核心调用示例'},
                    'callout': {'variant': 'warning', 'text': '实测 8GB 显存跑全量 bf16 可能吃紧。'},
                },
                {
                    'segment': 2, 'kind': 'comparison', 'heading': '基准对比',
                    'body': '主要指标如下。',
                    'table': {'headers': ['模型', '参数量', '定位得分'], 'rows': [['Marlin-2B', '2B', '66.6'], ['基线', '7B', '60.2']]},
                    'chart': {'type': 'bar', 'title': '定位得分对比', 'data': [['2B', 66.6], ['7B', 60.2], ['13B', 62.1]]},
                },
            ],
        }
        with patch('article.video_notes.writing.completion', return_value=reply):
            overview, notes = write_note(segments, lambda _: None)
        content = render(URL, overview, notes, segments, [(Frame(Path('x'), 50, '终端演示', '调用 `marlin.caption("video.mp4")`'), '/img/1')])
        self.assertIn('第一段说明原理。\n\n第二段包含公式 $E=mc^2$', content)
        self.assertIn(r'\<script\>', content)
        self.assertNotIn('https://evil.test', content)
        self.assertIn('- **协议**　采用 `Apache 2.0` 协议', content)
        self.assertIn('```mermaid\nflowchart LR', content)
        self.assertIn('```python\nmarlin.caption("video.mp4")', content)
        self.assertIn('> w 实测 8GB 显存跑全量 bf16 可能吃紧。', content)
        self.assertIn('| 模型 | 参数量 | 定位得分 |', content)
        self.assertIn('```chart\ntype: bar\ntitle: 定位得分对比', content)
        self.assertIn('调用 `marlin.caption("video.mp4")`', content)
        self.assertNotIn('待核对', content)
        self.assertNotIn('画面补充', content)
        self.assertEqual(frame_budget(68), 4)
        self.assertLessEqual(frame_budget(7200), 30)


class VideoJobTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='video-' + uuid.uuid4().hex[:12])
        self.owner = f'user_{self.user.pk}'
        self.client.force_authenticate(user=self.user)
        self.collection = Anthology.objects.create(title='视频测试', user_id=self.owner, type='article')
        self.data = {'collId': self.collection.pk, 'requestId': uuid.uuid4().hex, 'shareText': URL}
        self.url = '/api/article/video-notes/jobs'
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.uploads = self.root / 'local'
        self.uploads.mkdir()
        self.enterContext(override_settings(MEDIA_ROOT=self.root / 'media'))
        self.enterContext(patch.dict('os.environ', ODOC_VIDEO_ROOT=str(self.uploads)))

    def create(self):
        response = self.client.post(self.url, self.data, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return VideoNoteJob.objects.get(pk=response.data['data']['id'])

    @skipUnless(shutil.which('ffmpeg'), 'requires FFmpeg')
    def test_upload_through_ffmpeg_review_and_publish(self):
        from article.video_notes.writing import STRUCTURE
        from article.video_notes.study import REVIEW
        job = self.create()
        job.state = 'awaiting_upload'
        job.save()
        video = self.root / 'lesson.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'smptebars=size=480x320:rate=4', '-f', 'lavfi', '-i', 'sine=frequency=200',
                        '-vf', "drawbox=x=90:y=80:w=100:h=60:color=black:t=fill:enable='gte(t,6)'",
                        '-t', '12', '-c:v', 'mpeg4', '-c:a', 'aac', str(video)], check=True)
        self.assertEqual(self.client.post(f'{self.url}/{job.pk}/upload',
                         {'file': SimpleUploadedFile('lesson.mp4', video.read_bytes())}).status_code, 200)
        job.refresh_from_db()
        preview = f'{self.url}/{job.pk}/preview'

        def text(prompt, material):
            if prompt == STRUCTURE:
                return {'overview': '初版速览', 'sections': [
                    {'segment': 0, 'heading': '色块演示', 'body': '先核对背景'}]}
            if prompt.startswith(REVIEW):
                return {'additions': []}
            return {'overview': '复核后的速览'}

        def vision(*args, **kwargs):
            self.assertIn('初版速览', self.client.get(preview).json()['data']['content'])
            return json.dumps({'frame': 1, 'title': '图示', 'caption': '对照色块变化'})

        with patch('article.video_notes.audio_windows.transcribe', return_value=[
                [0, 2, '独立字幕原句'], [10, 11, '结尾更正']]), \
                patch('article.video_notes.writing.AIService.get_default_client_config', return_value={}), \
                patch('article.video_notes.frames.AIService.get_default_image_client_config', return_value={'model_id': 1}), \
                patch('article.video_notes.frames.AIService.chat_completion_messages', side_effect=vision), \
                patch('article.video_notes.writing.completion', side_effect=text), \
                patch('article.video_notes.pipeline.completion', side_effect=text):
            process(job, self.uploads)
        job.refresh_from_db()
        self.assertEqual(job.state, 'completed', job.message)
        self.assertEqual(job.message, '')
        article = Article.objects.get(pk=job.article_id)
        self.assertIn('初版速览', article.content)
        self.assertIn('对照色块变化', article.content)
        self.assertNotIn('画面补充', article.content)
        self.assertNotIn('待核对', article.content)
        self.assertNotIn('独立字幕原句', article.content)
        self.assertEqual(article.video_transcript.timeline['origins'], ['asr', 'asr'])
        self.assertGreaterEqual(Asset.objects.filter(linked_article=article).count(), 2)
        self.assertFalse((self.uploads / str(job.pk)).exists())

    def test_unreadable_audio_keeps_subtitles_for_separate_and_muxed_tracks(self):
        from article.video_notes.pipeline import generate
        job = self.create()
        work = self.uploads / 'attempt'
        work.mkdir()
        audio = work / 'broken'
        audio.write_bytes(b'bad track')
        rows = [[0, 5, '已有平台字幕']]
        for video in (None, audio):
            with self.subTest(video=video), \
                    patch('article.video_notes.pipeline.resolve_share', return_value=URL), \
                    patch('article.video_notes.pipeline.metadata', return_value={'duration': 5}), \
                    patch('article.video_notes.pipeline.fetch_tracks', return_value=(video, audio)), \
                    patch('article.video_notes.pipeline.platform_segments', return_value=rows), \
                    patch('article.video_notes.pipeline.duration', side_effect=VideoError('损坏')) as probe, \
                    patch('article.video_notes.pipeline.fill_audio') as fill, \
                    patch('article.video_notes.pipeline.write_note', return_value=(
                        '摘要', [{'segment': 0, 'heading': '示例', 'body': '正文'}])):
                result = generate(job, work, lambda *args, **kwargs: None)
                probe.assert_called_once_with(audio)
                fill.assert_not_called()
                self.assertEqual(result[4], rows)
                self.assertNotIn('issues', result[3][0])
                self.assertIn('音轨缺失或不可读', result[-1])

    def test_trashed_article_does_not_trigger_title_suffix(self):
        Article.objects.create(title='重复标题', content='旧稿', coll_id=self.collection.pk,
                               author=self.owner, is_valid=False)
        job = self.create()
        job.state = 'running'
        job.save()
        publish(job, ('重复标题', URL, '概要', [{'heading': '主题', 'body': '正文', 'segment': 0}],
                      [[0, 5, '语音']], {}, ''))
        job.refresh_from_db()
        self.assertEqual(job.title, '重复标题')
        self.assertEqual(Article.objects.get(pk=job.article_id).title, '重复标题')

    def test_chapter_expiration_blocks_actions_even_for_previously_cleaned_jobs(self):
        note, _, _, _ = self.publish_note_for_trash()
        for state in ('review', 'failed', 'awaiting_upload'):
            response = self.client.post(f'/api/article/video-notes/{note.pk}/review',
                                        {'chapter': 0, 'requestId': uuid.uuid4().hex}, format='json')
            pk = response.json()['data']['id']
            jobs = VideoNoteJob.objects.filter(pk=pk)
            jobs.update(state=state, updated_at=timezone.now() - timedelta(hours=25))
            clean_expired(self.uploads)
            self.assertFalse((self.uploads / pk).exists())
            self.assertEqual(jobs.get().state, 'expired')
            for saved in ('expired', 'failed'):
                jobs.update(state=saved)
                listed = self.client.get(self.url, {'collId': self.collection.pk}).json()['data']
                projected = next(item for item in listed if item['id'] == pk)
                self.assertEqual(projected['state'], 'expired')
                self.assertIn('从原笔记重新发起', projected['stage'])
                self.assertEqual(self.client.post(f'{self.url}/{pk}/retry').status_code, 409)
                response = self.client.post(f'{self.url}/{pk}/upload',
                                            {'file': SimpleUploadedFile('video.mp4', b'fixture')})
                self.assertEqual(response.status_code, 409)
                self.assertFalse((self.uploads / pk).exists())

    def test_owner_only_transcript_and_preview(self):
        job = self.create()
        job.state = 'running'
        job.save()
        directory = job_directory(self.uploads, job.pk, create=True)
        (directory / 'preview.json').write_text('{"content":"草稿"}')
        preview = f'{self.url}/{job.pk}/preview'
        self.assertEqual(self.client.get(preview).json()['data']['content'], '草稿')
        rows = [[t, t+1, '私有字幕' + str(t)] for t in range(121)]
        publish(job, ('课程', URL, '概要', [{'heading': '案例', 'body': '正文', 'segment': 0}], rows, {}, ''))
        job.refresh_from_db()
        url = f'/api/article/video-notes/{job.article_id}/transcript'
        result = self.client.get(url, {'q': '字幕120'})
        self.assertIn('no-store', result['Cache-Control'])
        self.assertEqual(result.json()['data']['rows'][0]['index'], 120)
        self.assertEqual(len(self.client.get(url, {'offset': 60}).json()['data']['rows']), 60)
        self.assertEqual(self.client.get(url, {'chapter': -1}).status_code, 400)
        detail = self.client.get('/api/article/detail/' + job.article_id)
        self.assertEqual(detail.status_code, 200)
        self.assertNotIn('私有字幕', str(detail.json()))
        for user in (User.objects.create_user(username='other'), None):
            self.client.force_authenticate(user=user)
            for path in (url, preview):
                self.assertIn(self.client.get(path).status_code, (401, 403, 404))

    @patch('article.video_notes.storage.CHUNK_BYTES', 4)
    def test_chunks_require_contiguous_offsets_and_valid_hash(self):
        job = self.create()
        job.state = 'awaiting_upload'
        job.save()
        url = f'{self.url}/{job.pk}/upload'

        session = uuid.uuid4().hex

        def send(offset, data, digest='', key=session):
            return self.client.post(url, {'file': SimpleUploadedFile('v.mp4', data), 'total': 10,
                                          'offset': offset, 'digest': digest, 'session': key}).status_code
        self.assertEqual(send(0, b'abcd', 'wrong'), 409)
        self.assertEqual(send(0, b'abcd'), 200)
        self.assertEqual(send(4, b'efgh', key=uuid.uuid4().hex), 409)
        self.assertEqual(self.client.post(f'{self.url}/{job.pk}/retry').status_code, 409)
        self.assertEqual(send(8, b'ij'), 409)
        self.assertEqual(send(4, b'efgh'), 200)
        self.assertEqual(send(4, b'efgh'), 200)
        self.assertEqual(send(8, b'ij'), 200)
        self.assertEqual((self.uploads / str(job.pk) / 'upload').read_bytes(), b'abcdefghij')

    def test_chapter_repair_requires_current_revision_and_keeps_manual_edits(self):
        note, _, _, _ = self.publish_note_for_trash()
        url = f'/api/article/video-notes/{note.pk}/review'
        result = self.client.post(url, {'chapter': 0, 'requestId': uuid.uuid4().hex}, format='json')
        self.assertEqual(result.status_code, 200)
        job = VideoNoteJob.objects.get(pk=result.json()['data']['id'])
        with patch('article.video_notes.jobs.generate', return_value=(
                '标题', URL, '复核摘要', [{'heading': '示例', 'body': '补充步骤', 'segment': 0}],
                [[1, 2, '示例']], {}, '')):
            process(job, self.uploads)
        preview = f'{self.url}/{job.pk}/preview'
        apply_url = f'{self.url}/{job.pk}/apply'
        before = self.client.get(preview).json()['data']
        note.content = '手工修改'
        note.save()
        self.assertEqual(self.client.post(apply_url, {'revision': before['revision']}).status_code, 409)
        after = self.client.get(preview).json()['data']
        self.assertTrue(after['changed'])
        self.assertEqual(self.client.post(apply_url, {'revision': after['revision']}).status_code, 200)
        self.assertEqual(self.client.post(apply_url, {'revision': after['revision']}).status_code, 404)
        note.refresh_from_db()
        self.assertTrue(note.content.startswith('手工修改'))
        self.assertIn('补充步骤', note.content)
        self.assertEqual(Article.objects.filter(coll_id=note.coll_id).count(), 1)

    def test_sync_restores_timeline_and_rejects_corrupt_rows(self):
        from utils.sync_policy import SyncError
        article, _, _, _ = self.publish_note_for_trash()
        sync = SyncManager(MemoryStorageClient(), '/video-index-test')
        data = sync.build_snapshot_data()
        index = next(item for item in data if item['model'] == 'article.videotranscript' and item['pk'] == article.pk)
        self.assertFalse(any(item['model'] == 'article.videonotejob' for item in data))
        expected = index['fields']['timeline']
        VideoTranscript.objects.filter(pk=article.pk).delete()
        sync.apply_snapshot_data(json.loads(json.dumps(data)))
        self.assertEqual(VideoTranscript.objects.get(pk=article.pk).timeline, expected)
        index['fields']['timeline']['rows'] = []
        with self.assertRaises(SyncError):
            sync.apply_snapshot_data(data)
        self.assertTrue(VideoTranscript.objects.get(pk=article.pk).timeline['rows'])

    def test_submit_retry_resume_and_permissions(self):
        job = self.create()
        self.assertEqual(self.create().pk, job.pk)
        with patch('article.video_notes.jobs.generate', side_effect=UploadNeeded('请上传视频')):
            process(job, self.uploads)
        self.assertEqual(self.client.get(self.url, {'collId': self.collection.pk}).json()['data'][0]['state'], 'awaiting_upload')
        upload = f'{self.url}/{job.pk}/upload'
        self.assertEqual(self.client.post(upload, {'file': SimpleUploadedFile('video.mp4', b'fixture')}).status_code, 200)
        self.assertEqual((self.uploads / str(job.pk) / 'upload').read_bytes(), b'fixture')
        self.assertEqual(self.client.post(f'{self.url}/{job.pk}/retry').status_code, 409)
        self.client.force_authenticate(user=User.objects.create_user(username='other-' + uuid.uuid4().hex[:10]))
        self.assertEqual(self.client.get(self.url, {'collId': self.collection.pk}).status_code, 404)
        self.assertEqual(self.client.post(upload, {}).status_code, 404)

    def test_download_cleanup_across_failure_and_retry(self):
        job = self.create()
        directory = self.uploads / str(job.pk)

        def fail_after_download(job, attempt, progress):
            (attempt / 'picture').write_bytes(b'download')
            (attempt / 'audio.wav').write_bytes(b'decoded audio')
            (attempt.parent / 'transcript.json').write_text('[]')
            raise VideoError('模型暂不可用')

        with patch('article.video_notes.jobs.generate', side_effect=fail_after_download):
            process(job, self.uploads)
        self.assertEqual([p.name for p in directory.iterdir()], ['transcript.json'])
        self.assertEqual(self.client.post(f'{self.url}/{job.pk}/retry').status_code, 200)

        def finish(job, attempt, progress):
            (attempt / 'picture').write_bytes(b'download')
            screenshot = attempt / 'frame.jpg'
            screenshot.write_bytes(b'finished screenshot')
            return ('成稿', URL, '摘要', [{'segment': 0, 'heading': '主题', 'body': '正文'}],
                    [[0, 5, '语音']], {0: Frame(screenshot, 2, '示例', '讲解')}, '')

        with patch('article.video_notes.jobs.generate', side_effect=finish):
            process(job, self.uploads)
        job.refresh_from_db()
        self.assertEqual(job.state, 'completed')
        self.assertFalse(directory.exists())
        asset = Asset.objects.get(linked_article_id=job.article_id)
        self.assertEqual((self.root / 'media' / asset.file_path).read_bytes(), b'finished screenshot')

    def test_expired_upload_cleanup_preserves_source_file_and_task(self):
        job = self.create()
        directory = self.uploads / str(job.pk)
        directory.mkdir()
        original = self.root / 'original.mp4'
        original.write_bytes(b'user video')
        shutil.copyfile(original, directory / 'upload')
        VideoNoteJob.objects.filter(pk=job.pk).update(state='failed')
        clean_expired(self.uploads)
        self.assertTrue((directory / 'upload').is_file())
        VideoNoteJob.objects.filter(pk=job.pk).update(updated_at=timezone.now() - timedelta(hours=25))
        clean_expired(self.uploads)
        self.assertFalse(directory.exists())
        self.assertTrue(original.is_file())
        self.assertTrue(VideoNoteJob.objects.filter(pk=job.pk).exists())

    def publish_note_for_trash(self):
        job = self.create()
        job.state = 'running'
        job.save()
        frame = self.root / 'frame.jpg'
        frame.write_bytes(b'finished screenshot')
        publish(job, ('教程', URL, '摘要', [{'heading': '主题', 'body': '正文', 'segment': 0}],
                      [[0, 5, '语音']], {0: Frame(frame, 2, '示例', '讲解')}, ''))
        job.refresh_from_db()
        note = Article.objects.get(pk=job.article_id)
        asset = Asset.objects.get(linked_article=note)
        photo = self.root / 'media' / asset.file_path
        self.assertTrue(photo.resolve().is_relative_to((self.root / 'media').resolve()))
        return note, asset, photo, frame

    def test_video_image_survives_restore_and_is_removed_only_after_purge_commit(self):
        note, asset, photo, frame = self.publish_note_for_trash()
        delete_url = f'/api/article/delete/{note.pk}'
        trash_url = f'/api/article/trash/{note.pk}'

        with patch('article.views.RagClient.delete_article'):
            self.assertEqual(self.client.delete(delete_url).status_code, 200)
            self.assertTrue(photo.is_file())
            self.assertEqual(self.client.post(f'{trash_url}/restore').status_code, 200)
            self.assertEqual(self.client.get(f'/api/resource/view/{asset.pk}').status_code, 200)
            self.assertEqual(self.client.delete(delete_url).status_code, 200)

        with patch('article.views.refresh_anthology_stats', side_effect=RuntimeError('rollback')):
            with self.captureOnCommitCallbacks(execute=True), self.assertRaises(RuntimeError):
                self.client.delete(trash_url)
        self.assertTrue(photo.is_file())
        asset.refresh_from_db()
        self.assertEqual(asset.linked_article_id, note.pk)

        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(trash_url).status_code, 200)
            self.assertTrue(photo.is_file())
        self.assertFalse(photo.exists())
        self.assertEqual(frame.read_bytes(), b'finished screenshot')
        self.assertFalse(Asset.objects.filter(pk=asset.pk).exists())
        self.assertFalse(Article.objects.filter(pk=note.pk).exists())
        self.assertEqual(self.client.delete(trash_url).status_code, 404)
        for model, pk in [('article.article', note.pk), ('article.videotranscript', note.pk), ('assets.asset', asset.pk)]:
            state = SyncEntityState.objects.get(model_label=model, object_pk=pk)
            self.assertTrue(state.is_deleted)
            self.assertTrue(state.content_hash.startswith('!'))

    def test_video_image_referenced_by_another_trashed_note_survives_purge(self):
        note, asset, photo, _ = self.publish_note_for_trash()
        Article.objects.create(
            title='另一篇笔记', coll_id=self.collection.pk, author=self.owner,
            content=note.content, is_valid=False,
        )
        Article.objects.filter(pk=note.pk).update(is_valid=False)

        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(f'/api/article/trash/{note.pk}').status_code, 200)

        asset.refresh_from_db()
        self.assertIsNone(asset.linked_article_id)
        self.assertTrue(photo.is_file())

    def test_cleanup_preserves_unowned_directories_and_rejects_job_symlinks(self):
        job = self.create()
        VideoNoteJob.objects.filter(pk=job.pk).update(state='completed')
        outside = self.root / 'outside'
        outside.mkdir()
        sentinel = outside / 'original.mp4'
        sentinel.write_bytes(b'user video outside runtime')
        self.assertTrue(outside.resolve().is_relative_to(self.root.resolve()))
        self.assertFalse(outside.resolve().is_relative_to(self.uploads.resolve()))
        unknown = self.uploads / str(uuid.uuid4())
        unknown.mkdir()
        (unknown / 'unrelated.txt').write_bytes(b'unrelated file')
        linked = self.uploads / str(job.pk)
        linked.symlink_to(outside, target_is_directory=True)
        for _ in range(2):
            clean_expired(self.uploads)
            self.assertEqual((unknown / 'unrelated.txt').read_bytes(), b'unrelated file')
            self.assertEqual(sentinel.read_bytes(), b'user video outside runtime')
            self.assertTrue(linked.is_symlink())
        for operation in [lambda: job_directory(self.uploads, job.pk, create=True),
                          lambda: remove_job_directory(self.uploads, job.pk)]:
            with self.assertRaises(VideoError):
                operation()
        self.assertEqual(sentinel.read_bytes(), b'user video outside runtime')

    def test_cleanup_rejects_unvalidated_root_before_deleting_files(self):
        with patch('article.video_notes.storage.shutil.rmtree') as remove, self.assertRaises(VideoError):
            clean_expired(Path('/'))
        remove.assert_not_called()

    def test_atomic_publish_and_sync_round_trip(self):
        job = self.create()
        job.state = 'running'
        job.save()
        frame = self.root / 'frame.jpg'
        frame.write_bytes(b'jpeg-fixture')
        rows = [[61, 65, '选择字段']]
        result = ('教程', URL, '先选字段', [{'heading': '配置', 'body': '选择字段', 'segment': 0}], rows, {0: Frame(frame, 2, '示例', '讲解')}, '')
        with patch.object(VideoNoteJob, 'save', side_effect=RuntimeError('interrupted')), self.assertRaises(RuntimeError):
            publish(job, result)
        self.assertFalse(list((self.root / 'media').rglob('*.jpg')))
        self.assertFalse(Article.objects.filter(coll_id=self.collection.pk).exists())
        publish(job, result)
        publish(job, result)
        job.refresh_from_db()
        article = Article.objects.get(coll_id=self.collection.pk)
        asset = Asset.objects.get(linked_article=article)
        self.assertEqual(job.article_id, article.pk)
        self.assertIn(asset.id, article.content)
        self.assertEqual(article.creation_source, 'video_note')
        for path in ['list', 'tree-list']:
            response = self.client.get('/api/article/' + path, {'collId': self.collection.pk}).json()
            self.assertEqual(response['data'][0]['creationSource'], 'video_note')
        storage = MemoryStorageClient()
        sync = SyncManager(storage, '/video-test')
        self.assertNotIn(VideoNoteJob, sync.models.iter_target_models())
        self.assertIn(VideoTranscript, sync.models.iter_target_models())
        transcript = VideoTranscript.objects.get(pk=article.pk)
        payload = serializers.serialize('json', [transcript])
        restored_index = next(serializers.deserialize('json', payload)).object
        self.assertEqual(restored_index.pk, article.pk)
        self.assertEqual(restored_index.timeline['rows'], [[61000, 65000, '选择字段']])
        self.assertEqual(sync.models.drop_local_only_settings([{'model': 'article.videonotejob'}]), [])
        snapshot = json.loads(serializers.serialize('json', [article, asset]))
        with patch.object(sync.media, 'collect_media_relative_paths', return_value=([asset.file_path], [])), \
             patch.object(sync.media, 'released_book_rel_paths', return_value=[]):
            manifest = sync.media.build_v2_media_manifest()
        sync.media.upload_v2_blobs(manifest)
        with override_settings(MEDIA_ROOT=self.root / 'restored'):
            sync.media.restore_v2_media(manifest)
            self.assertEqual((self.root / 'restored' / asset.file_path).read_bytes(), frame.read_bytes())
        restored = list(serializers.deserialize('json', json.dumps(snapshot)))[0].object
        self.assertEqual((restored.creation_source, restored.content, restored.source_url),
                         ('video_note', article.content, URL))

    def test_manual_source_readonly_and_file_import(self):
        article_data = {'title': '手记', 'content': '我写的', 'collId': self.collection.pk, 'creationSource': 'video_note'}
        response = self.client.post('/api/article/create', article_data, format='json').json()
        self.assertEqual(response['data']['creationSource'], 'manual')
        saved = self.client.put('/api/article/update/' + response['data']['articleId'],
                                {'creationSource': 'imported', 'content': '修改后'}, format='json').json()
        self.assertEqual(saved['data']['creationSource'], 'manual')
        file = SimpleUploadedFile('readme.md', b'# Imported\nBody')
        imported = self.client.post('/api/article/import-file/', {'collId': self.collection.pk, 'file': file}).json()
        self.assertEqual(imported['data']['creationSource'], 'imported')

from .audio_windows import fill_audio
from .checkpoints import Checkpoints, save
from .scenes import scan
import requests

from utils.web_parser import WebParserError
from .frames import choose_frames
from .sources import fetch_tracks, metadata, resolve_share
from .storage import UploadNeeded, VideoError
from .timeline import Segments
from .transcript import duration, platform_segments
from .writing import completion, overview_for, render, write_note


def generate(job, work, progress):
    spec = {}
    if job.article_id:
        from .repairs import target
        from .storage import scope
        spec = scope(work.parent.parent, job)
        target(job)
    start = spec.get('start', 0)
    uploaded = work.parent / 'upload'
    source, title = job.source_url, job.title
    segments = []
    expected_duration = 0
    canonical = work.parent / 'canonical.txt'
    if uploaded.is_file():
        if canonical.is_file():
            source = canonical.read_text()
        video = audio = uploaded
    else:
        progress('解析平台与字幕')
        try:
            source = resolve_share(source)
        except (requests.RequestException, WebParserError, VideoError):
            raise UploadNeeded('无法访问分享链接，可以上传视频继续') from None
        canonical.write_text(source)
        info = metadata(source)
        expected_duration = info.get('duration') or 0
        title = (info.get('title') or '视频笔记')[:240]
        progress('获取视频与音轨', title=job.title if spec else title)
        segments = platform_segments(info, source)
        video, audio = fetch_tracks(info, work, source, bool(segments))
    length = 0
    if video:
        try:
            length = duration(video)
        except VideoError:
            if not segments:
                raise
            if audio == video:
                audio = None
            video = None
    stop = spec.get('end')
    if stop:
        length = min(length, stop)
        expected_duration = min(expected_duration, stop)
    segments = sorted(row for row in segments if row[1] > start and (not stop or row[0] < stop))
    issues = []
    platform = list(segments)
    if audio:
        try:
            audio_duration = length if audio == video else min(duration(audio), stop or float("inf"))
        except VideoError:
            if not segments:
                raise
            audio = None
    cache = Checkpoints(work.parent, source, [video, audio])
    if audio:
        if expected_duration and audio_duration + max(3, expected_duration * .02) < expected_duration:
            if not segments:
                raise UploadNeeded('平台只返回了部分音轨，请上传完整视频继续')
            issues.append('平台音轨不完整，末段语音可能缺失')
        segments, missing = fill_audio(audio, work, audio_duration, segments, cache, progress, start)
        issues.extend(missing)
    else:
        issues.append('音轨缺失或不可读，本次仅依据平台字幕生成')
    if not segments:
        if not video or length <= start:
            raise VideoError('没有识别到语音或字幕，请确认视频内容')
        return visual_note(video, work, start, length, cache, progress, issues, source, title)
    if max(length, expected_duration) - segments[-1][1] > 60 and not audio:
        issues.append(f'{int(segments[-1][1])} 秒之后无平台字幕')
    if length and length + 5 < expected_duration:
        issues.append(f'{int(length)} 秒后缺少视频画面')

    def preview(summary, parts, index, count):
        intro = f'已整理 {index}/{count} 批 · 初步速览'
        text = summary.get('summary', '') if isinstance(summary, dict) else (summary if isinstance(summary, str) else '')
        if text:
            intro += '　' + text
        save(work.parent / 'preview.json', {'content': render(source, intro, parts, segments, [])})

    gaps = []
    overview, notes = write_note(segments, progress, title or '', cache=cache, preview=preview, issues=gaps)
    save(work.parent / 'preview.json', {'content': render(source, overview, notes, segments, [])})
    if video:
        scenes = scan(video, length, cache, progress, issues, start)
        frames, warning = choose_frames(video, work, notes, segments, length, scenes=scenes, cache=cache,
                                        progress=progress, issues=issues)
    else:
        frames, warning = {}, '仅取得字幕或音频，未附视频截图'
    if warning:
        issues.append(warning)

    for i, reason in gaps:
        issues.append(f'{int(segments[i][0])} 秒 {reason}')
    message = '；'.join(dict.fromkeys(issues))[:400]
    return title or '视频笔记', source, overview, notes, Segments(segments, platform), frames, message


def visual_note(video, work, start, length, cache, progress, issues, source, title):
    # Empty text is an internal time anchor. It must not become a fabricated transcript.
    segments = [[start, length, '']]
    notes = [{'heading': '画面演示', 'segment': 0, 'body': '原视频未识别到语音或字幕，以下结合关键画面整理内容。'}]
    scenes = scan(video, length, cache, progress, issues, start)
    frames, warning = choose_frames(video, work, notes, segments, length, scenes=scenes, cache=cache,
                                    progress=progress, issues=issues)
    if not frames:
        raise VideoError('未取得可用字幕或有效画面，请检查素材和转写模型')
    if warning:
        issues.append(warning)
    notes[0]['visual_facts'] = [[f.title, f.caption] for f in frames.values()]
    gaps = []
    overview = overview_for(notes, completion, gaps)
    notices = ['未识别到语音字幕，本次仅依据视频画面生成', *issues, *(text for _, text in gaps)]
    message = '；'.join(dict.fromkeys(notices))[:400]
    return title or '视频笔记', source, overview, notes, segments, frames, message

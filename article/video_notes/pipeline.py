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
            issues.append('平台音轨不完整，末段需核对')
        segments, missing = fill_audio(audio, work, audio_duration, segments, cache, progress, start)
        issues.extend(missing)
    else:
        issues.append('音轨缺失或不可读，平台字幕覆盖范围未经语音核对')
    if not segments:
        if not video or length <= start:
            raise VideoError('没有识别到语音或字幕，请确认视频内容')
        return visual_note(video, work, start, length, cache, progress, issues, source, title)
    if max(length, expected_duration) - segments[-1][1] > 60 and not audio:
        issues.append(f'{int(segments[-1][1])} 秒之后无字幕')
    if length and length + 5 < expected_duration:
        issues.append(f'{int(length)} 秒后缺少画面')

    def preview(summary, parts, index, count):
        intro = f'已整理 {index}/{count} 批 · 初步速览，画面尚未核对'
        if isinstance(summary, str):
            intro += '　' + summary
        save(work.parent / 'preview.json', {'content': render(source, intro, parts, segments, [])})

    gaps = []
    overview, notes = write_note(segments, progress, title or '', cache=cache, preview=preview, issues=gaps)
    save(work.parent / 'preview.json', {'content': render(source, overview, notes, segments, [])})
    if video:
        scenes = scan(video, length, cache, progress, issues, start)
        frames, warning = choose_frames(video, work, notes, segments, length, scenes=scenes, cache=cache,
                                        progress=progress, issues=issues)
    else:
        frames, warning = {}, '仅取得字幕或音频，未能核对画面'
    if warning:
        issues.append(warning)

    def chapter(at):
        return max((n for n in notes if segments[n['segment']][0] <= at),
                   key=lambda n: n['segment'], default=notes[0])

    for frame in frames.values():
        part = chapter(frame.second)
        detail = part.get('parts', [part])[0]
        detail.setdefault('visual_facts', []).append([frame.title, frame.caption[:240], frame.fact])
        if frame.fact:
            part.setdefault('evidence', []).append((frame.second, frame.fact))
    if frames:
        progress('结合画面更新全片速览')
        overview = overview_for(notes, completion, gaps)
    for i, reason in gaps:
        issues.append(f'{int(segments[i][0])} 秒 {reason}')
    for issue in dict.fromkeys(issues):
        prefix = issue.split('–')[0].split(' ')[0]
        chapter(int(prefix) if prefix.isdigit() else 0).setdefault('issues', []).append(issue)
    message = f'有 {len(set(issues))} 项待核对，详见对应章节' if issues else ''
    return title or '视频笔记', source, overview, notes, Segments(segments, platform), frames, message


def visual_note(video, work, start, length, cache, progress, issues, source, title):
    # Empty text is an internal time anchor. It must not become a fabricated transcript.
    segments = [[start, length, '']]
    notes = [{'heading': '画面演示', 'segment': 0, 'body': '没有可用字幕，请结合下方原图与讲解阅读。'}]
    scenes = scan(video, length, cache, progress, issues, start)
    frames, warning = choose_frames(video, work, notes, segments, length, scenes=scenes, cache=cache,
                                    progress=progress, issues=issues)
    if not frames:
        raise VideoError('未取得可用字幕或有效画面，请检查素材和转写模型')
    if warning:
        issues.append(warning)
    notes[0]['visual_facts'] = [[f.title, f.caption, f.fact] for f in frames.values()]
    notes[0]['evidence'] = [(f.second, f.fact) for f in frames.values() if f.fact]
    gaps = []
    overview = overview_for(notes, completion, gaps)
    notes[0]['issues'] = ['未取得语音字幕', *issues, *(text for _, text in gaps)]
    return title or '视频笔记', source, overview, notes, segments, frames, '未取得字幕，请核对画面笔记'

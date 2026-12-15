"""Fill uncovered speech without replacing platform subtitles."""
import subprocess
import wave
from pathlib import Path

from .asr_models import configured_model
from .storage import VideoError
from .transcript import INPUT_OPTIONS, transcribe


def gaps(rows: list, length: float):
    cursor = 0.
    for start, end, _ in sorted(rows):
        if start - cursor >= 2:
            yield cursor, min(start, length)
        cursor = max(cursor, end)
        if cursor >= length:
            return
    if length - cursor >= 2:
        yield cursor, length


def fill_audio(audio: Path, work: Path, length: float, rows: list, cache, progress, begin=0) -> tuple[list, list]:
    missing = list(gaps(rows, length)) if rows else [(0, length)]
    if not missing:
        return sorted(rows), []
    # Use Whisper's local Silero VAD on overlapping windows. Only the core owns a segment.
    spans = [(offset, min(offset + 600, length)) for offset in range(int(begin), int(length) + 1, 600)
             if offset < length and any(a < offset + 600 and b > offset for a, b in missing)]
    output, issues = list(rows), []
    for index, (start, end) in enumerate(spans):
        progress(f'核对音轨 {index + 1}/{len(spans)}')
        left, right = max(0, start - 3), min(length, end + 3)

        def decode(left=left, right=right):
            clip = work / 'window.wav'
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', str(left), *INPUT_OPTIONS,
                            '-i', str(audio), '-t', str(right-left), '-vn', '-ar', '16000', '-ac', '1',
                            str(clip)], capture_output=True, check=True, timeout=180)
            with wave.open(str(clip)) as stream:
                if stream.getnframes() / stream.getframerate() < right-left-2:
                    raise VideoError('音频窗口不完整')
            return transcribe(clip, work, right-left)

        try:
            local = cache.run('speech', [configured_model(), left, right], decode)
        except (VideoError, subprocess.SubprocessError, wave.Error) as exc:
            if isinstance(exc, VideoError) and '模型' in str(exc):
                issues.append(f'{int(start)}–{int(length)} 秒转写模型不可用')
                break
            issues.append(f'{int(start)}–{int(end)} 秒音轨未能核对')
            continue
        if not local and not rows:
            issues.append(f'{int(start)}–{int(end)} 秒未识别到语音，请确认是否静默')
        for a, b, text in local:
            mid = left + (a + b) / 2
            if begin <= mid and start <= mid < end and any(lo <= mid < hi for lo, hi in missing):
                output.append([a + left, min(b + left, length), text])
    return sorted(output), issues

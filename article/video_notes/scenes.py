"""Bounded memory, independent of transcript density. Scan low-res, revisit at source resolution."""
import subprocess
from pathlib import Path

from PIL import Image, ImageChops

from .transcript import INPUT_OPTIONS


def scan_window(video: Path, start: int, length: float) -> list:
    width, height = 320, 180
    run = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', str(start), *INPUT_OPTIONS,
                          '-i', str(video), '-t', str(length), '-an', '-vf', 'fps=2,scale=320:180',
                          '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, check=True, timeout=240)
    stride = width * height
    if len(run.stdout) / stride + 3 < length * 2:
        raise ValueError('incomplete video window')
    previous, changes = None, []
    pending = None
    for i in range(len(run.stdout) // stride):
        current = Image.frombytes('L', (width, height), run.stdout[i * stride:(i + 1) * stride])
        at = start + i / 2
        if previous is None:
            changes.append(at)
        else:
            diff = ImageChops.difference(previous, current)
            # Detect meaningful slide/UI updates while ignoring subtle motion-graphic jitter.
            pixels = sum(diff.histogram()[35:])
            if pixels >= 80:
                pending = at
            elif pending is not None:
                if pending - changes[-1] >= 3:
                    changes.append(pending)
                pending = None
            if at - changes[-1] >= 60 or (pixels > stride * .32 and at - changes[-1] >= 4):
                changes.append(at)
        previous = current
    if pending and pending - changes[-1] >= 3:
        changes.append(pending)
    return changes


def scan(video: Path, duration: float, cache, progress, issues: list, begin=0) -> list:
    times = []
    for start in range(int(begin), int(duration + .999), 120):
        length = min(120, duration - start)
        progress(f'扫描画面 {start // 60} / {int(duration // 60)} 分钟')
        try:
            times.extend(cache.run('scene', [start, length], lambda start=start, length=length:
                                   scan_window(video, start, length)))
        except (ValueError, OSError, subprocess.SubprocessError):
            issues.append(f'{start}–{int(start + length)} 秒画面扫描失败')
    return [t for t in times if t >= begin]

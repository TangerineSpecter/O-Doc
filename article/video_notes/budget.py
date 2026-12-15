"""Use serialized UTF-8 bytes as a conservative estimate for byte-fallback tokenizers."""
import json
import os

from .storage import VideoError


def output_tokens() -> int:
    return min(int(os.getenv('ODOC_VIDEO_OUTPUT_TOKENS', '4800')), window() // 3)


def window() -> int:
    return max(0, int(os.getenv('ODOC_VIDEO_CONTEXT_TOKENS', '32768')))


def size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())


def capacity() -> int:
    return min(int(os.getenv('ODOC_VIDEO_INPUT_TOKENS', '32768')), window() * 9 // 10 - output_tokens()) - 256


def transcript_batches(rows: list, prompt: str, title: str) -> list:
    # Reserve room for review notes, adjacent context and JSON framing.
    limit = min(20000, capacity() - size(prompt) - size(title) - 1200)
    if limit < 512:
        raise VideoError('模型上下文不足，请检查视频输入与输出预算')
    batches, batch, used = [], [], 0
    for i, (start, _, text) in enumerate(rows):
        pieces = [text]
        while pieces:
            piece = pieces.pop()
            cost = size([i, piece]) + 1
            if cost > limit:
                mid = len(piece) // 2
                pieces.extend([piece[mid:], piece[:mid]])
                continue
            if batch:
                elapsed = start - rows[batch[0][0]][0]
                pause = start - rows[batch[-1][0]][1]
                if used + cost > limit or elapsed >= 480 or (elapsed >= 240 and
                        (pause >= 1.5 or batch[-1][1].endswith(('。', '！', '？', '.')))):
                    batches.append(batch)
                    batch, used = [], 0
            batch.append([i, piece])
            used += cost
    if batch:
        batches.append(batch)
    return batches

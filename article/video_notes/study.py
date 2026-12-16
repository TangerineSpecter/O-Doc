"""Bounded chapter extraction, source review and hierarchical synthesis."""
from utils.bounded_completion import AIBoundedRequestError, AIOutputTruncated, AIStreamIncomplete
from .budget import capacity, size
from .storage import VideoError


REVIEW = """核对字幕与本段笔记，只补充真正遗漏的关键条件、步骤、代码、参数、公式、例外或末尾更正。
只返回 JSON {"additions":[{"segment":真实字幕编号,"label":"简短要点","detail":"依据原文精炼补充或更正"}]}。
无重要遗漏时返回 {"additions":[]}。不要复述已有内容，不要挑剔停顿或口语噪声。"""
SUMMARY = '按材料写全片速览，1 至 2 句话直接给出核心结论与适用前提。返回 JSON {"overview":"简明概述"}。'


def review_batch(ask, batch: list, notes: list, issues: list) -> None:
    allowed = {i for i, _ in batch}
    projection = [[n['heading'], n['body'], n.get('items', [])] for n in notes]
    if size([batch, projection]) + size(REVIEW) + 200 > capacity():
        if len(batch) == 1:
            return
        mid = len(batch) // 2
        for half in (batch[:mid], batch[mid:]):
            nearby = [n for n in notes if half[0][0] <= n['segment'] <= half[-1][0]]
            review_batch(ask, half, nearby or [min(notes, key=lambda n: abs(n['segment'] - half[0][0]))], issues)
        return
    for attempt in range(2):
        try:
            result = ask(REVIEW, [batch, projection])
            additions = result.get('additions', [])
            if not isinstance(additions, list):
                raise ValueError
            if not additions:
                return
            for item in additions:
                if not isinstance(item, dict):
                    continue
                i = item.get('segment')
                if type(i) is not int or i not in allowed or not all(
                        isinstance(item.get(k), str) and item[k].strip() for k in ('label', 'detail')):
                    continue
                target = max((n for n in notes if n['segment'] <= i), key=lambda n: n['segment'], default=notes[0])
                row = (item['label'].strip()[:100], item['detail'].strip()[:1600])
                target.setdefault('items', [])
                if row not in target['items']:
                    target['items'].append(row)
            return
        except (ValueError, TypeError, KeyError, RuntimeError, TimeoutError, VideoError):
            if not attempt:
                continue
            return


def extract(ask, prompt, material, validate, depth=0):
    batch = material['segments']
    try:
        response = ask(prompt, material)
        return response, validate(response, {i for i, _ in batch})
    except (AIOutputTruncated, AIStreamIncomplete, VideoError, AIBoundedRequestError) as exc:
        if isinstance(exc, AIBoundedRequestError) and exc.status_code not in (400, 413, 422):
            raise
        if depth >= 6:
            raise
        if len(batch) == 1:
            i, text = batch[0]
            if len(text) < 128:
                raise
            mid = len(text) // 2
            batch = [[i, text[:mid]], [i, text[mid:]]]
        mid = len(batch) // 2
        output = []
        for half in (batch[:mid], batch[mid:]):
            _, rows = extract(ask, prompt, {**material, 'segments': half}, validate, depth + 1)
            output.extend(rows)
        return {}, output


def summarize(ask, items: list) -> str:
    level = items
    while level:
        groups, group, used = [], [], 2
        for item in level:
            cost = size(item) + 1
            if cost + 2 > capacity() - 512:
                raise VideoError('单项摘要超出模型预算')
            if group and used + cost > capacity() - 512:
                groups.append(group)
                group, used = [], 2
            group.append(item)
            used += cost
        groups.append(group)
        if len(level) > 1 and len(groups) >= len(level):
            raise VideoError('汇总预算不足')
        level = []
        for group in groups:
            overview = ask(SUMMARY, group).get('overview')
            if not isinstance(overview, str) or not overview.strip():
                raise VideoError('缺少速览')
            level.append(overview[:600])
        if len(level) == 1:
            return level[0]
    raise VideoError('无可汇总材料')

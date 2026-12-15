"""Bounded chapter extraction, source review and hierarchical synthesis."""
from utils.bounded_completion import AIBoundedRequestError, AIOutputTruncated, AIStreamIncomplete
from .budget import capacity, size
from .storage import VideoError


REVIEW = """核对字幕与本段笔记，重点查遗漏的条件、步骤、公式、单位、例子、例外和末尾更正。
只返回 JSON {"additions":[{"segment":真实字幕编号,"label":"要点","detail":"依据原文补充或更正"}],
"checked":[已逐条核对的全部字幕编号],"uncertain":[真实字幕编号]}。无遗漏时仅 additions 和 uncertain 为空，checked 必填。不要复述已有内容，不确定就标记。"""
SUMMARY = '按材料写全片速览，保留有条件的结论和末尾更正。返回 JSON {"overview":"简明概述"}。'


def review_batch(ask, batch: list, notes: list, issues: list) -> None:
    allowed = {i for i, _ in batch}
    for attempt in range(2):
        projection = [[n['heading'], n['body'], n['items']] for n in notes]
        if size([batch, projection]) + size(REVIEW) + 200 > capacity():
            if len(batch) == 1:
                issues.append((batch[0][0], '复核材料超出预算'))
                return
            mid = len(batch) // 2
            for half in (batch[:mid], batch[mid:]):
                nearby = [n for n in notes if half[0][0] <= n['segment'] <= half[-1][0]]
                review_batch(ask, half, nearby or [min(notes, key=lambda n: abs(n['segment'] - half[0][0]))], issues)
            return
        try:
            prompt = REVIEW if not attempt else REVIEW + '再次复核，并返回所有已检查的字幕编号。'
            result = ask(prompt, [batch, projection])
            additions = result['additions']
            uncertain = result['uncertain']
            if not isinstance(additions, list) or not isinstance(uncertain, list):
                raise ValueError
            checked = {i for i in result.get('checked', []) if type(i) is int}
            missing = allowed - checked
            if missing:
                if not attempt and not additions:
                    continue
                issues.append((min(missing), f'有 {len(missing)} 条字幕未确认覆盖'))
            for i in uncertain:
                issues.append((i if type(i) is int and i in allowed else batch[0][0], '原文信息待核对'))
            if not additions:
                return
            for item in additions:
                i = item['segment']
                if type(i) is not int or i not in allowed or not all(
                        isinstance(item[k], str) and item[k].strip() for k in ('label', 'detail')):
                    raise ValueError
                target = max((n for n in notes if n['segment'] <= i), key=lambda n: n['segment'], default=notes[0])
                row = (item['label'][:100], item['detail'][:1600])
                if row not in target['items']:
                    target['items'].append(row)
        except (ValueError, TypeError, KeyError, RuntimeError, TimeoutError, VideoError):
            if not attempt:
                continue
            issues.append((batch[0][0], '本段复核未完成'))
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

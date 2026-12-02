"""Atomic, synced receipts make retries incapable of duplicating a memo."""
from difflib import SequenceMatcher
from django.db import transaction
from learning.locking import domain_lock
from utils.source_urls import canonical_url
from .models import Memo, MemoCapture
from .vector_sync import schedule_memo_vector_sync

ALLOWED_SOURCE_KINDS = {'web', 'article', 'book', 'memo'}


def sanitize_sources(raw_sources) -> list[dict]:
    if not isinstance(raw_sources, list):
        return []
    cleaned = []
    seen = set()
    for item in raw_sources[:6]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get('kind') or '').strip()
        if kind not in ALLOWED_SOURCE_KINDS:
            continue
        title = str(item.get('title') or '').strip()[:120]
        if kind == 'web':
            url = canonical_url(str(item.get('url') or ''))
            if not url or ('web', url) in seen:
                continue
            seen.add(('web', url))
            domain = str(item.get('domain') or '').strip()[:100]
            cleaned.append({'kind': 'web', 'title': title or domain or url[:80], 'url': url, 'domain': domain})
            continue
        target_id = str(item.get('id') or '').strip()[:64]
        if not target_id or (kind, target_id) in seen:
            continue
        seen.add((kind, target_id))
        entry = {'kind': kind, 'id': target_id, 'title': title or target_id}
        coll_id = str(item.get('coll_id') or item.get('collId') or '').strip()[:64]
        if coll_id and kind in ('article', 'book'):
            entry['coll_id'] = coll_id
        cleaned.append(entry)
    return cleaned


def commit_capture(key: str, owner: str, agent, arguments: dict):
    with domain_lock(), transaction.atomic():
        existing = MemoCapture.objects.filter(pk=key).first()
        if existing:
            return Memo.objects.filter(pk=existing.memo_id).first() if existing.memo_id else None
        content = str(arguments.get('content') or '').strip()
        if not content or len(content) > 500:
            raise ValueError('随手记正文必须为 1～500 字')
        tag = str(arguments.get('tag') or '').strip()
        if len(tag) > 120:
            raise ValueError('标签不能超过 120 字')
        sources = sanitize_sources(arguments.get('sources'))
        recent = Memo.objects.filter(user_id=owner, is_valid=True).order_by('-created_at')[:50]
        if any(SequenceMatcher(None, content, m.content).ratio() >= .85 for m in recent):
            MemoCapture.objects.create(id=key, owner_id=owner, agent_id=str(agent.pk), reason='与近期闪念重复，已跳过')
            return None
        memo = Memo.objects.create(
            user_id=owner,
            creator_type='agent',
            creator_id=str(agent.pk),
            creator_name=agent.name[:150],
            content=content,
            tag=tag,
            sources=sources,
            is_pinned=False,
        )
        MemoCapture.objects.create(id=key, owner_id=owner, agent_id=str(agent.pk), memo_id=str(memo.pk))
        transaction.on_commit(lambda: schedule_memo_vector_sync(str(memo.pk)))
        return memo


def skip_capture(key: str, owner: str, agent, reason: str):
    with domain_lock(), transaction.atomic():
        return MemoCapture.objects.get_or_create(pk=key, defaults={'owner_id': owner, 'agent_id': str(agent.pk), 'reason': reason[:300]})[0]

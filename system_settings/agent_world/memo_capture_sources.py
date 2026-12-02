"""Read-only source collection, web discovery, and whitelist normalization for memo capture."""
import logging
import re
from urllib.parse import urlsplit

from anthology.models import Anthology
from article.models import Article, ArticleAnnotationComment
from book_analysis.models import BookAnalysis, GraphNode, Revision
from memos.models import Memo
from utils.source_urls import canonical_url, duplicate_source_key

logger = logging.getLogger(__name__)


def _plain_excerpt(text: str, limit: int = 220) -> str:
    cleaned = re.sub(r'```[\s\S]*?```', ' ', text or '')
    cleaned = re.sub(r'<[^>]+>', ' ', cleaned)
    cleaned = re.sub(r'!\[[^\]]*\]\([^)]+\)', ' ', cleaned)
    cleaned = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', cleaned)
    cleaned = re.sub(r'[#>*_`~\-\[\]()]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned[:limit]


def collect_account_recent(owner: str, limit: int = 40) -> tuple[list[str], set[str]]:
    """Collect recent memos across the whole account (user + all agents) to prevent repeats."""
    rows = list(
        Memo.objects.filter(user_id=owner, is_valid=True)
        .order_by('-created_at')
        .values('content', 'sources')[:limit]
    )
    contents = [str(row['content'])[:160] for row in rows if row.get('content')]
    recent_urls = set()
    for row in rows:
        for src in (row.get('sources') or []):
            if isinstance(src, dict) and src.get('kind') == 'web':
                key = duplicate_source_key(str(src.get('url') or ''))
                if key:
                    recent_urls.add(key)
    return contents, recent_urls


def collect_existing_tags(owner: str, limit: int = 30) -> list[str]:
    return list(
        Memo.objects.filter(user_id=owner, is_valid=True)
        .exclude(tag='')
        .values_list('tag', flat=True)
        .distinct()[:limit]
    )


def collect_knowledge_anchors(owner: str, enabled: bool = True) -> tuple[list[dict], dict[str, dict]]:
    """Collect bounded personal high-density anchors (articles, highlights, books, user memos)."""
    if not enabled:
        return [], {}

    anchors = []
    whitelist: dict[str, dict] = {}

    personal_colls = list(
        Anthology.objects.filter(user_id=owner, is_valid=True)
        .exclude(type='agent')
        .values_list('coll_id', flat=True)
    )
    if personal_colls:
        base_articles = Article.objects.filter(author=owner, coll_id__in=personal_colls, is_valid=True)
        recent_articles = list(base_articles.order_by('-updated_at').values('article_id', 'coll_id', 'title', 'content')[:4])
        older_articles = list(base_articles.order_by('updated_at').values('article_id', 'coll_id', 'title', 'content')[:4])
        seen_article_ids = set()
        for row in recent_articles + older_articles:
            aid = row['article_id']
            if aid in seen_article_ids:
                continue
            seen_article_ids.add(aid)
            excerpt = _plain_excerpt(row.get('content') or '', 220)
            if not excerpt and not row.get('title'):
                continue
            ref = f'article:{aid}'
            title = str(row.get('title') or '未命名文章').strip()[:120]
            anchors.append({'ref': ref, 'kind': 'article', 'title': title, 'excerpt': excerpt})
            whitelist[ref] = {'kind': 'article', 'id': aid, 'coll_id': row['coll_id'], 'title': title}

        try:
            comments = list(
                ArticleAnnotationComment.objects.select_related('annotation', 'annotation__article')
                .filter(
                    is_valid=True,
                    creator_type='user',
                    creator_id=owner,
                    annotation__is_valid=True,
                    annotation__article__is_valid=True,
                    annotation__article__coll_id__in=personal_colls,
                )
                .order_by('-created_at')[:4]
            )
            for item in comments:
                art = item.annotation.article
                ref = f'article:{art.article_id}'
                quote = _plain_excerpt(item.annotation.selected_text, 100)
                note = _plain_excerpt(item.content, 120)
                anchors.append({
                    'ref': ref,
                    'kind': 'highlight',
                    'title': str(art.title or '文章批注').strip()[:120],
                    'excerpt': f'划线「{quote}」｜批注：{note}' if quote else note,
                })
                whitelist.setdefault(ref, {
                    'kind': 'article',
                    'id': art.article_id,
                    'coll_id': art.coll_id,
                    'title': str(art.title or '未命名文章').strip()[:120],
                })
        except Exception:
            logger.warning('Memo capture failed reading article highlights for owner=%s', owner)

    try:
        analyses = list(
            BookAnalysis.objects.select_related('book', 'book__anthology')
            .filter(
                book__anthology__user_id=owner,
                book__anthology__is_valid=True,
                book__is_valid=True,
            )
            .exclude(published_revision='')
            .order_by('-updated_at')[:3]
        )
        for analysis in analyses:
            rev = Revision.objects.filter(pk=analysis.published_revision).first()
            if not rev:
                continue
            summary = _plain_excerpt(str((rev.overview or {}).get('summary') or ''), 200)
            concepts = list(
                GraphNode.objects.filter(revision=rev)
                .order_by('ordinal')
                .values_list('name', flat=True)[:6]
            )
            if not summary and not concepts:
                continue
            ref = f'book:{analysis.book_id}'
            title = str(analysis.book.title or '未命名图书').strip()[:120]
            anchors.append({
                'ref': ref,
                'kind': 'book',
                'title': title,
                'excerpt': summary,
                'concepts': [str(c)[:40] for c in concepts if c],
            })
            whitelist[ref] = {
                'kind': 'book',
                'id': analysis.book_id,
                'coll_id': analysis.book.anthology_id,
                'title': title,
            }
    except Exception:
        logger.warning('Memo capture failed reading book analysis for owner=%s', owner)

    user_memos = Memo.objects.filter(user_id=owner, creator_type='user', is_valid=True)
    recent_memos = list(user_memos.order_by('-created_at').values('memo_id', 'content', 'tag')[:4])
    older_memos = list(user_memos.order_by('created_at').values('memo_id', 'content', 'tag')[:4])
    seen_memo_ids = set()
    for row in recent_memos + older_memos:
        mid = row['memo_id']
        if mid in seen_memo_ids:
            continue
        seen_memo_ids.add(mid)
        excerpt = _plain_excerpt(row.get('content') or '', 180)
        if not excerpt:
            continue
        ref = f'memo:{mid}'
        title = excerpt[:48] + ('…' if len(excerpt) > 48 else '')
        anchors.append({
            'ref': ref,
            'kind': 'memo',
            'title': title,
            'tag': str(row.get('tag') or '')[:60],
            'excerpt': excerpt,
        })
        whitelist[ref] = {'kind': 'memo', 'id': mid, 'title': title}

    return anchors[:16], whitelist


def run_web_discovery(
    memo_config: dict,
    queries: list[dict],
    recent_urls: set[str],
    deadline: float,
    check=None,
) -> tuple[list[dict], dict[str, dict], bool]:
    """Execute bounded Tavily discovery searches; returns (materials, url_whitelist, search_failed)."""
    search_server_id = str((memo_config or {}).get('search_server_id') or '').strip()
    if not search_server_id or not queries:
        return [], {}, False

    from .publish_search import search

    materials = []
    whitelist: dict[str, dict] = {}
    seen_dup_keys = set(recent_urls)
    search_failed = False

    for item in queries[:2]:
        if check:
            check()
        query = str(item.get('query') or '').strip()
        if not query:
            continue
        mode = 'news' if item.get('mode') == 'news' else 'topic'
        try:
            rows = search(
                {'search_server_id': search_server_id},
                query,
                mode,
                days=14,
                deadline=deadline,
                max_results=5,
            )
        except Exception as exc:
            logger.warning('Memo capture web search failed query=%s error=%s', query[:80], exc)
            search_failed = True
            continue

        for row in rows:
            url = canonical_url(str(row.get('url') or ''))
            dup_key = duplicate_source_key(url)
            if not url or not dup_key or dup_key in seen_dup_keys:
                continue
            seen_dup_keys.add(dup_key)
            domain = (urlsplit(url).hostname or '').lower()
            title = str(row.get('title') or '').strip()[:120]
            snippet = _plain_excerpt(str(row.get('summary') or ''), 320)
            entry = {
                'title': title or domain,
                'url': url,
                'domain': domain,
                'published_at': row.get('published_at'),
                'snippet': snippet,
            }
            materials.append(entry)
            whitelist[url] = {
                'kind': 'web',
                'title': title or domain or url[:80],
                'url': url,
                'domain': domain,
            }
            if len(materials) >= 8:
                return materials, whitelist, search_failed

    return materials, whitelist, search_failed


def normalize_sources(
    source_urls,
    kb_refs,
    web_whitelist: dict[str, dict],
    kb_whitelist: dict[str, dict],
) -> list[dict]:
    """Filter model-cited references strictly against verified whitelists."""
    sources = []
    seen = set()

    if isinstance(source_urls, list):
        for raw_url in source_urls:
            if not isinstance(raw_url, str):
                continue
            url = canonical_url(raw_url)
            entry = web_whitelist.get(url)
            if entry and ('web', url) not in seen:
                seen.add(('web', url))
                sources.append(dict(entry))
                if len(sources) >= 4:
                    return sources

    if isinstance(kb_refs, list):
        for raw_ref in kb_refs:
            if not isinstance(raw_ref, str):
                continue
            ref = raw_ref.strip()
            entry = kb_whitelist.get(ref)
            key = (entry['kind'], entry['id']) if entry else None
            if entry and key not in seen:
                seen.add(key)
                sources.append(dict(entry))
                if len(sources) >= 4:
                    return sources

    return sources

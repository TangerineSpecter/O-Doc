"""Private, immutable transcript. Offsets are stable even when headings are edited."""
from .checkpoints import digest


class Segments(list):
    def __init__(self, rows, platform):
        super().__init__(rows)
        known = {tuple(row) for row in platform}
        self.origins = ['platform' if tuple(row) in known else 'asr' for row in rows]


def timeline(source: str, segments: list, notes: list, owner: str) -> dict:
    rows = [[round(start * 1000), max(round(start * 1000) + 1, round(end * 1000)), text]
            for start, end, text in segments]
    headings = {note['segment']: note['heading'] for note in notes}
    starts = sorted({0, *headings})
    data = {'version': 1, 'owner': owner, 'source': source, 'rows': rows,
            'origins': getattr(segments, 'origins', ['unknown'] * len(rows)),
            'chapters': [[i, headings.get(i, '开场')] for i in starts]}
    return {**data, 'digest': digest(data)}


def valid(data, owner):
    try:
        return (data['version'] == 1 and data['owner'] == owner and bool(data['rows'])
                and len(data['origins']) == len(data['rows']) and data['chapters'][0][0] == 0
                and all(type(i) is int and 0 <= i < len(data['rows']) and isinstance(title, str)
                        for i, title in data['chapters'])
                and all(0 <= a < b and isinstance(text, str) for a, b, text in data['rows'])
                and data['digest'] == digest({k: v for k, v in data.items() if k != 'digest'}))
    except (IndexError, KeyError, ValueError, TypeError):
        return False


def page(data: dict, query: str, offset: int, chapter: int | None) -> dict:
    rows = data['rows']
    chapters = data['chapters']
    sections = [{'index': i, 'title': title, 'start_ms': rows[i][0],
                 'end_ms': rows[chapters[k+1][0]][0] if k+1 < len(chapters) else rows[-1][1]}
                for k, (i, title) in enumerate(chapters)]
    start = 0 if chapter is None else chapter
    end = next((i for i, _ in chapters if i > start), len(rows)) if chapter is not None else len(rows)
    needle = query.casefold()
    matches = [i for i in range(start, end) if rows[i][2] and (not needle or needle in rows[i][2].casefold())]
    return {'source': data['source'], 'chapters': sections, 'total': len(matches),
            'rows': [{'index': i, 'start_ms': rows[i][0], 'end_ms': rows[i][1], 'text': rows[i][2],
                      'origin': data['origins'][i], 'before': rows[i-1][2] if needle and i else '',
                      'after': rows[i+1][2] if needle and i+1 < len(rows) else ''}
                     for i in matches[offset:offset + 60]]}

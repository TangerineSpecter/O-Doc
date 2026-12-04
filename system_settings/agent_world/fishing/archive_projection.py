"""Fold verified closed trips into one recoverable baseline per resident."""
from collections import Counter
from copy import deepcopy
from datetime import date, time, timedelta
import re

from django.utils.dateparse import parse_datetime

from system_settings.sync_state import canonical_hash
from ..life_time import local_time
from .daily import COUNTERS, project_trip

ARCHIVE_SCHEMA_VERSION = 3


def point(ended_at, trip_id):
    at = parse_datetime(ended_at) if isinstance(ended_at, str) else ended_at
    if at is None:
        raise ValueError('钓鱼归档缺少明确时间')
    return [local_time(at).isoformat(timespec='milliseconds'), str(trip_id)]


def validate(archive):
    if archive['through'] != point(*archive['through']) or not re.fullmatch(r'[a-f0-9]{64}', archive['source']):
        raise ValueError('钓鱼归档边界或来源摘要无效')
    experience = 0
    for day, counters in archive['days'].items():
        if (date.fromisoformat(day).isoformat() != day or set(counters) != {*COUNTERS, 'trips'} or
                any(type(value) is not int or value < 0 for value in counters.values())):
            raise ValueError('钓鱼归档日汇总无效')
        experience += counters['experience']
    if type(archive['experience']) is not int or experience != archive['experience']:
        raise ValueError('钓鱼归档的累计经验与日汇总不一致')
    for entry in archive['discoveries'].values():
        if (type(entry['count']) is not int or entry['count'] <= 0 or entry['max_weight'] <= 0 or
                entry['first_event'] != point(*entry['first_event']) or
                entry['record_event'] != point(*entry['record_event']) or
                not isinstance(entry['record_actor'], str) or not isinstance(entry['first_caught_at'], str)):
            raise ValueError('钓鱼归档图鉴记录无效')
    if len(archive['recent']) > 3 or any(at != point(*at) or not isinstance(name, str) for at, name in archive['recent']):
        raise ValueError('钓鱼归档近期鱼获无效')


def add_catch(discoveries, catch, actor_name, event_at, event_id):
    fish = catch['fish_id']
    at = point(event_at, event_id)
    entry = discoveries.setdefault(fish, {'count': 0, 'max_weight': 0, 'first_caught_at': catch['caught_at'],
                                           'first_event': at, 'record_event': at, 'record_actor': actor_name})
    entry['count'] += 1
    if at < entry['first_event']:
        entry.update(first_caught_at=catch['caught_at'], first_event=at)
    if catch['weight'] > entry['max_weight'] or (catch['weight'] == entry['max_weight'] and at < entry['record_event']):
        entry.update(max_weight=catch['weight'], record_actor=actor_name, record_event=at)


def extend(previous, trip, events, *, projection=None):
    """Add a verified trip once. The source digest binds the exact removed prefix."""
    identity, fields = str(trip['pk']), trip['fields']
    through = point(fields['ended_at'], identity)
    if previous and through <= previous['through']:
        raise ValueError('钓鱼归档范围重复或倒退')
    projection = projection or project_trip([trip, *events], identity)
    result = deepcopy(previous) if previous else {'experience': 0, 'stock': {}, 'discoveries': {},
                                                   'recent': [], 'days': {}, 'source': ''}
    stock = Counter(result['stock'])
    for row in events:
        event = row['fields']
        data = event['data']
        if event['kind'] == 'cast':
            stock['bait.' + data['bait']] -= 1
        if catch := data.get('catch'):
            stock['fish.' + catch['fish_id']] += 1
            add_catch(result['discoveries'], catch, fields['actor_name'], event['created_at'], row['pk'])
            result['recent'].append([point(event['created_at'], row['pk']), catch['name']])
    result['recent'] = sorted(result['recent'], reverse=True)[:3]
    result['stock'] = {sku: quantity for sku, quantity in stock.items() if quantity}
    for row in projection['days']:
        totals = result['days'].setdefault(row['date'], dict.fromkeys((*COUNTERS, 'trips'), 0))
        for key, value in row['counters'].items():
            totals[key] += value
        result['experience'] += row['counters']['experience']
    if departed := fields['departed_at']:
        departed_day = point(departed, '')[0][:10]
        result['days'].setdefault(departed_day, dict.fromkeys((*COUNTERS, 'trips'), 0))['trips'] += 1
    result['through'] = through
    result['source'] = canonical_hash([result['source'], projection['source']])
    return result


def archived_residents(owner):
    from .models import FishingIntegrity

    return FishingIntegrity.objects.filter(pk=owner).values_list('archived', flat=True).first() or {}


def archived_days(owner, start, end):
    first_at = local_time(start)
    first = (first_at.date() + timedelta(days=first_at.time() != time.min)).isoformat()
    last = local_time(end).date().isoformat()
    for actor, entry in archived_residents(owner).items():
        for day, counts in entry['days'].items():
            if first <= day < last:
                yield actor, day, counts

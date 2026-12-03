import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.db.models import QuerySet
from rest_framework.request import Request
from django.db.models import BigIntegerField, BooleanField, Count, Exists, F, Func, Max, OuterRef, Q, Sum
from django.db.models.functions import Coalesce, TruncDate, TruncHour
from .models import AgentTokenUsage, AgentTokenUsageDaily
from system_settings.agent_world.life_time import local_time, storage_time

SHANGHAI = ZoneInfo('Asia/Shanghai')
METRIC_SUM_FIELDS = (
    'input_tokens', 'output_tokens', 'total_tokens',
    'large_model_tokens', 'decision_model_tokens',
    'request_count', 'incomplete_count', 'execution_count',
)


def empty_metrics() -> dict:
    return {field: 0 for field in METRIC_SUM_FIELDS}


def merge_metrics(left: dict, right: dict) -> dict:
    return {field: int(left.get(field) or 0) + int(right.get(field) or 0) for field in METRIC_SUM_FIELDS}


def decision_model_filter() -> Q:
    # Structured decision connections share a stable namespace; keep legacy JEV
    # snapshots classified correctly after the connection registry was added.
    return (Q(model_key__startswith='decision:') | Q(provider_key__startswith='decision:') |
            Q(provider_name__iexact='TypeSafe JEV') | Q(model_name__istartswith='jev-'))


class ArchivedRequestExists(Func):
    function = 'jsonb_exists'
    output_field = BooleanField()

    def as_sqlite(self, compiler, connection, **extra_context):
        return super().as_sql(
            compiler, connection, template="JSON_TYPE(%(expressions)s)) IS NOT NULL",
            arg_joiner=", '$.' || JSON_QUOTE(", **extra_context,
        )


def visible_usage(request: Request | None = None) -> QuerySet:
    archived = AgentTokenUsageDaily.objects.filter(
        owner_key=OuterRef('owner_key'),
        agent_key=OuterRef('agent_key'),
        task_key=OuterRef('task_key'),
        purpose=OuterRef('purpose'),
        day=OuterRef('token_archive_day'),
    ).filter(ArchivedRequestExists(F('request_facts'), OuterRef('pk')))
    rows = AgentTokenUsage.objects.alias(
        token_archive_day=TruncDate('started_at', tzinfo=SHANGHAI),
    ).filter(~Exists(archived))
    if request is not None:
        from utils.drf_utils import get_current_user_identifier
        owner = get_current_user_identifier(request)
        rows = rows.filter(Q(owner_key='') | Q(owner_key=owner))
    return rows


def visible_daily(request: Request | None = None) -> QuerySet:
    rows = AgentTokenUsageDaily.objects.all()
    if request is not None:
        from utils.drf_utils import get_current_user_identifier
        owner = get_current_user_identifier(request)
        rows = rows.filter(Q(owner_key='') | Q(owner_key=owner))
    return rows


def archive_boundary(request: Request | None = None) -> str | None:
    latest_day = visible_daily(request).aggregate(latest=Max('day'))['latest']
    return (latest_day + timedelta(days=1)).isoformat() if latest_day else None


def filtered_usage(request: Request) -> QuerySet:
    rows = visible_usage(request)
    params = request.query_params
    today = local_time().date()
    if params.get('all') != '1':
        start = datetime.strptime(params.get('start_date') or str(today), '%Y-%m-%d').date()
        end = datetime.strptime(params.get('end_date') or str(today), '%Y-%m-%d').date()
        if start > end:
            raise ValueError('开始日期不能晚于结束日期')
        rows = rows.filter(started_at__gte=storage_time(datetime.combine(start, time.min, SHANGHAI)),
                           started_at__lt=storage_time(datetime.combine(end + timedelta(days=1), time.min, SHANGHAI)))
    for param, field in (('agent_id', 'agent_key'), ('task_id', 'task_key'), ('record_id', 'record_key')):
        key = params.get(param)
        if key is not None:
            rows = rows.filter(**{field: key})
    purpose = params.get('purpose')
    if purpose:
        # A well-formed but unused purpose simply matches no rows; rejecting it would hide
        # legacy values such as combat_preparation that the UI still lists.
        if not re.fullmatch(r'[a-z_]{1,40}', purpose):
            raise ValueError('调用用途无效')
        rows = rows.filter(purpose=purpose)
    if params.get('other') == '1':
        rows = rows.filter(task_key='')
    return rows


def filtered_daily(request: Request) -> QuerySet:
    params = request.query_params
    # Per-execution record lookups only exist in unarchived raw detail rows.
    if params.get('record_id') is not None:
        return AgentTokenUsageDaily.objects.none()
    rows = visible_daily(request)
    today = local_time().date()
    if params.get('all') != '1':
        start = datetime.strptime(params.get('start_date') or str(today), '%Y-%m-%d').date()
        end = datetime.strptime(params.get('end_date') or str(today), '%Y-%m-%d').date()
        if start > end:
            raise ValueError('开始日期不能晚于结束日期')
        rows = rows.filter(day__gte=start, day__lte=end)
    for param, field in (('agent_id', 'agent_key'), ('task_id', 'task_key')):
        key = params.get(param)
        if key is not None:
            rows = rows.filter(**{field: key})
    purpose = params.get('purpose')
    if purpose:
        if not re.fullmatch(r'[a-z_]{1,40}', purpose):
            raise ValueError('调用用途无效')
        rows = rows.filter(purpose=purpose)
    if params.get('other') == '1':
        rows = rows.filter(task_key='')
    return rows


def metrics() -> dict:
    decision_model = decision_model_filter()
    return {
        'input_tokens': Coalesce(Sum('input_tokens'), 0, output_field=BigIntegerField()),
        'output_tokens': Coalesce(Sum('output_tokens'), 0, output_field=BigIntegerField()),
        'large_model_tokens': Coalesce(
            Sum('total_tokens', filter=~decision_model, output_field=BigIntegerField()),
            0, output_field=BigIntegerField()),
        'decision_model_tokens': Coalesce(
            Sum('total_tokens', filter=decision_model, output_field=BigIntegerField()),
            0, output_field=BigIntegerField()),
        # Keep this alias after sums that read the model field of the same name.
        'total_tokens': Coalesce(Sum('total_tokens'), 0, output_field=BigIntegerField()),
        'request_count': Count('id'),
        'incomplete_count': Count('id', filter=Q(usage_complete=False) | Q(status='running')),
        'execution_count': Count('record_key', distinct=True, filter=~Q(record_key='')),
    }


def daily_metrics() -> dict:
    return {
        'input_tokens': Coalesce(Sum('input_tokens'), 0, output_field=BigIntegerField()),
        'output_tokens': Coalesce(Sum('output_tokens'), 0, output_field=BigIntegerField()),
        'large_model_tokens': Coalesce(Sum('large_model_tokens'), 0, output_field=BigIntegerField()),
        'decision_model_tokens': Coalesce(Sum('decision_model_tokens'), 0, output_field=BigIntegerField()),
        'total_tokens': Coalesce(Sum('total_tokens'), 0, output_field=BigIntegerField()),
        'request_count': Coalesce(Sum('request_count'), 0, output_field=BigIntegerField()),
        'incomplete_count': Coalesce(Sum('incomplete_count'), 0, output_field=BigIntegerField()),
        'execution_count': Coalesce(Sum('execution_count'), 0, output_field=BigIntegerField()),
    }


def daily_unassigned_metrics() -> dict:
    return {
        'input_tokens': Coalesce(Sum('unassigned_input_tokens'), 0, output_field=BigIntegerField()),
        'output_tokens': Coalesce(Sum('unassigned_output_tokens'), 0, output_field=BigIntegerField()),
        'large_model_tokens': Coalesce(Sum('unassigned_large_model_tokens'), 0, output_field=BigIntegerField()),
        'decision_model_tokens': Coalesce(Sum('unassigned_decision_model_tokens'), 0, output_field=BigIntegerField()),
        'total_tokens': Coalesce(Sum('unassigned_total_tokens'), 0, output_field=BigIntegerField()),
        'request_count': Coalesce(Sum('unassigned_request_count'), 0, output_field=BigIntegerField()),
        'incomplete_count': Coalesce(Sum('unassigned_incomplete_count'), 0, output_field=BigIntegerField()),
    }


def total(rows: QuerySet, daily_rows: QuerySet | None = None) -> dict:
    raw = rows.aggregate(**metrics())
    if daily_rows is None:
        return finish_metrics(raw)
    archived = daily_rows.aggregate(**daily_metrics())
    return finish_metrics(merge_metrics(raw, archived))


def finish_metrics(result: dict) -> dict:
    result['collected'] = result['request_count'] > 0
    result['average_tokens'] = round(result['total_tokens'] / result['execution_count']) if result['execution_count'] else None
    return result


def summary(rows: QuerySet, request: Request) -> dict:
    daily_rows = filtered_daily(request)
    raw_total = rows.aggregate(**metrics())
    archived_total = daily_rows.aggregate(**daily_metrics())
    has_archived = archived_total['request_count'] > 0
    result = finish_metrics(merge_metrics(raw_total, archived_total))

    days_map: dict = {}
    for item in rows.annotate(day=TruncDate('started_at', tzinfo=SHANGHAI)).values('day').annotate(**metrics()):
        day_key = item.pop('day')
        days_map[day_key] = item
    for item in daily_rows.values('day').annotate(**daily_metrics()):
        day_key = item.pop('day')
        if day_key in days_map:
            days_map[day_key] = merge_metrics(days_map[day_key], item)
        else:
            days_map[day_key] = item
    result['days'] = [
        {'day': day_key, **finish_metrics(dict(days_map[day_key]))}
        for day_key in sorted(days_map)
    ]

    params = request.query_params
    today = local_time().date().isoformat()
    start = params.get('start_date') or today
    end = params.get('end_date') or today
    if params.get('all') != '1' and start == end:
        if raw_total['request_count'] == 0 and has_archived:
            result['hours'] = []
        else:
            hourly = {}
            hour_rows = (rows.annotate(hour=TruncHour('started_at', tzinfo=SHANGHAI))
                         .values('hour').annotate(**metrics()).order_by('hour'))
            for item in hour_rows:
                hour = local_time(item.pop('hour')).strftime('%H')
                hourly[hour] = finish_metrics(item)
            empty_hour = finish_metrics(empty_metrics())
            result['hours'] = [
                {'hour': f'{hour:02d}', **hourly.get(f'{hour:02d}', empty_hour)}
                for hour in range(24)
            ]

    accessible_raw = visible_usage(request)
    accessible_daily = visible_daily(request)
    agents_map: dict[str, str] = {}
    for item in accessible_daily.values('agent_key').annotate(name=Max('agent_name')):
        agents_map[item['agent_key']] = item['name'] or ''
    for item in accessible_raw.values('agent_key').annotate(name=Max('agent_name')):
        if item['name'] or item['agent_key'] not in agents_map:
            agents_map[item['agent_key']] = item['name'] or ''
    result['agents'] = [
        {'agent_key': key, 'name': name}
        for key, name in sorted(agents_map.items(), key=lambda pair: (pair[1], pair[0]))
    ]

    tasks_map: dict[str, str] = {}
    for item in accessible_daily.exclude(task_key='').values('task_key').annotate(name=Max('task_name')):
        tasks_map[item['task_key']] = item['name'] or ''
    for item in accessible_raw.exclude(task_key='').values('task_key').annotate(name=Max('task_name')):
        if item['name'] or item['task_key'] not in tasks_map:
            tasks_map[item['task_key']] = item['name'] or ''
    result['tasks'] = [
        {'task_key': key, 'name': name}
        for key, name in sorted(tasks_map.items(), key=lambda pair: (pair[1], pair[0]))
    ]
    result['detail_archived'] = has_archived
    result['archived_before'] = archive_boundary(request)
    return result


def breakdown(rows: QuerySet, group: str, page: int, request: Request | None = None) -> dict:
    all_rows = rows
    daily_rows = filtered_daily(request) if request is not None else AgentTokenUsageDaily.objects.none()
    mapping = {'agent': ('agent_key', 'agent_name'), 'task': ('task_key', 'task_name'),
               'purpose': ('purpose', None), 'record': ('record_key', 'task_name')}
    if group not in mapping:
        raise ValueError('统计维度无效')
    key, name = mapping[group]

    if group == 'record':
        scoped_rows = rows.exclude(**{key: ''})
        annotations = metrics()
        annotations['last_at'] = Max('started_at')
        annotations['name'] = Max(name)
        groups = scoped_rows.values(key).annotate(**annotations).order_by('-last_at', key)
        count = groups.count()
        items = []
        for item in groups[(page - 1) * 30:page * 30]:
            item['last_at'] = local_time(item['last_at']).isoformat()
            item['key'] = item.pop(key)
            item.setdefault('name', item['key'])
            items.append(finish_metrics(item))
        result = {'items': items, 'total': count, 'page': page, 'has_more': page * 30 < count}

        unassigned_rows = all_rows.filter(record_key='')
        raw_unassigned = unassigned_rows.aggregate(**metrics(), last_at=Max('started_at'))
        daily_unassigned_qs = daily_rows.filter(unassigned_request_count__gt=0)
        archived_unassigned = daily_unassigned_qs.aggregate(**daily_unassigned_metrics(), last_at=Max('last_at'))
        archived_unassigned['execution_count'] = 0

        merged_unassigned = merge_metrics(raw_unassigned, archived_unassigned)
        result['unassigned'] = None
        if merged_unassigned['request_count']:
            last_times = [t for t in (raw_unassigned['last_at'], archived_unassigned['last_at']) if t is not None]
            merged_unassigned['last_at'] = local_time(max(last_times)).isoformat() if last_times else None
            purpose_map: dict[str, dict] = {}
            for item in unassigned_rows.values('purpose').annotate(**metrics()):
                pkey = item.pop('purpose')
                purpose_map[pkey] = item
            for item in daily_unassigned_qs.values('purpose').annotate(**daily_unassigned_metrics()):
                pkey = item.pop('purpose')
                item['execution_count'] = 0
                if pkey in purpose_map:
                    purpose_map[pkey] = merge_metrics(purpose_map[pkey], item)
                else:
                    purpose_map[pkey] = item
            merged_unassigned['purposes'] = [
                {'key': pkey, **finish_metrics(dict(stats))}
                for pkey, stats in sorted(purpose_map.items(), key=lambda pair: (-pair[1]['total_tokens'], pair[0]))
            ]
            result['unassigned'] = finish_metrics(merged_unassigned)
        if request is not None:
            result['detail_archived'] = daily_rows.exists()
            result['archived_before'] = archive_boundary(request)
        return result

    scoped_rows = rows.exclude(**{key: ''}) if group == 'task' else rows
    scoped_daily = daily_rows.exclude(**{key: ''}) if group == 'task' else daily_rows

    raw_ann = metrics()
    raw_ann['last_at'] = Max('started_at')
    daily_ann = daily_metrics()
    daily_ann['last_at'] = Max('last_at')
    if name:
        raw_ann['name'] = Max(name)
        daily_ann['name'] = Max(name)

    merged: dict[str, dict] = {}
    for item in scoped_daily.values(key).annotate(**daily_ann):
        gkey = item.pop(key)
        merged[gkey] = {
            'key': gkey,
            'name': item.pop('name', gkey) if name else gkey,
            'last_at': item.pop('last_at'),
            **{field: int(item.get(field) or 0) for field in METRIC_SUM_FIELDS},
        }
    for item in scoped_rows.values(key).annotate(**raw_ann):
        gkey = item.pop(key)
        item_name = item.pop('name', gkey) if name else gkey
        item_last = item.pop('last_at')
        if gkey not in merged:
            merged[gkey] = {
                'key': gkey,
                'name': item_name or gkey,
                'last_at': item_last,
                **{field: int(item.get(field) or 0) for field in METRIC_SUM_FIELDS},
            }
        else:
            existing = merged[gkey]
            for field in METRIC_SUM_FIELDS:
                existing[field] += int(item.get(field) or 0)
            if item_name:
                existing['name'] = item_name
            if item_last and (existing['last_at'] is None or item_last > existing['last_at']):
                existing['last_at'] = item_last

    ordered = sorted(merged.values(), key=lambda item: (-item['total_tokens'], item['key']))
    count = len(ordered)
    items = []
    for item in ordered[(page - 1) * 30:page * 30]:
        entry = dict(item)
        entry['last_at'] = local_time(entry['last_at']).isoformat() if entry['last_at'] else None
        items.append(finish_metrics(entry))
    result = {'items': items, 'total': count, 'page': page, 'has_more': page * 30 < count}
    if request is not None:
        result['detail_archived'] = scoped_daily.exists()
        result['archived_before'] = archive_boundary(request)
    return result


def record_summaries(keys: list[str], request: Request | None = None) -> dict:
    rows = visible_usage(request).filter(record_key__in=keys)
    results = {key: {'collected': False, 'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0,
                     'request_count': 0, 'incomplete_count': 0, 'execution_count': 0,
                     'large_model_tokens': 0, 'decision_model_tokens': 0,
                     'average_tokens': None, 'agents': []} for key in keys}
    for item in rows.values('record_key').annotate(**metrics()):
        key = item.pop('record_key')
        results[key] = {**finish_metrics(item), 'agents': []}
    for item in rows.values('record_key', 'agent_key').annotate(name=Max('agent_name'), **metrics()):
        key = item.pop('record_key')
        item['key'] = item.pop('agent_key')
        results[key]['agents'].append(finish_metrics(item))
    return results

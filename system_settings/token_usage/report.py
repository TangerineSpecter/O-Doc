"""从同一次明细遍历生成报告和汇总；大文件写入临时存储而非媒体目录。"""
import json
from tempfile import SpooledTemporaryFile

from django.db.models import QuerySet
from django.http import FileResponse
from rest_framework.request import Request

from .queries import filtered_daily, finish_metrics
from .content import current_device_id, request_content
from system_settings.agent_world.life_time import local_time

REPORT_FIELDS = (
    'id', 'agent_key', 'agent_name', 'task_key', 'task_name', 'record_key',
    'purpose', 'phase', 'model_key', 'model_name', 'provider_key', 'provider_name',
    'attempt', 'status', 'input_tokens', 'output_tokens', 'total_tokens',
    'cached_tokens', 'reasoning_tokens', 'usage_complete', 'started_at', 'ended_at',
)
DAILY_REPORT_FIELDS = (
    'day', 'agent_key', 'agent_name', 'task_key', 'task_name', 'purpose',
    'input_tokens', 'output_tokens', 'total_tokens', 'cached_tokens', 'reasoning_tokens',
    'large_model_tokens', 'decision_model_tokens', 'request_count', 'incomplete_count',
    'failed_count', 'execution_count', 'last_at',
)
GROUP_FIELDS = {
    'by_task': ('task_key', 'task_name'),
    'by_purpose': ('purpose',),
    'by_phase': ('purpose', 'phase'),
    'by_model_provider': ('model_key', 'model_name', 'provider_key', 'provider_name'),
}


class ObservationSelectionChanged(ValueError):
    """The selected request set changed while its report was being built."""


def new_metrics() -> dict:
    return dict(input_tokens=0, output_tokens=0, total_tokens=0, request_count=0,
                incomplete_count=0, failed_count=0, running_count=0, records=set(),
                archived_executions=0)


def add_metrics(stats: dict, row: dict) -> None:
    for field in ('input_tokens', 'output_tokens', 'total_tokens'):
        if row[field] is not None:
            stats[field] += row[field]
    stats['request_count'] += 1
    stats['incomplete_count'] += int(not row['usage_complete'] or row['status'] == 'running')
    stats['failed_count'] += int(row['status'] == 'failed')
    stats['running_count'] += int(row['status'] == 'running')
    if row['record_key']:
        stats['records'].add(row['record_key'])


def add_daily_metrics(stats: dict, row: dict) -> None:
    stats['input_tokens'] += int(row['input_tokens'] or 0)
    stats['output_tokens'] += int(row['output_tokens'] or 0)
    stats['total_tokens'] += int(row['total_tokens'] or 0)
    stats['request_count'] += int(row['request_count'] or 0)
    stats['incomplete_count'] += int(row['incomplete_count'] or 0)
    stats['failed_count'] += int(row['failed_count'] or 0)
    stats['archived_executions'] += int(row['execution_count'] or 0)


def finish(stats: dict) -> dict:
    result = {key: value for key, value in stats.items() if key not in ('records', 'archived_executions')}
    result['execution_count'] = len(stats['records']) + int(stats.get('archived_executions') or 0)
    return finish_metrics(result)


def effective_filters(request: Request, now) -> dict:
    params = request.query_params
    result = {key: params[key] for key in
              ('agent_id', 'task_id', 'record_id', 'purpose') if key in params}
    if params.get('other') == '1':
        result['other'] = '1'
    if params.get('all') == '1':
        result['all'] = '1'
    else:
        result.update(start_date=params.get('start_date') or str(now.date()),
                      end_date=params.get('end_date') or str(now.date()))
    return result


def export_report(rows: QuerySet, request: Request, *, observation: dict | None = None) -> FileResponse:
    content_option = '1' if observation is not None else request.query_params.get('include_content', '0')
    if content_option not in ('0', '1'):
        raise ValueError('正文导出参数无效')
    include_content = content_option == '1'
    if include_content and observation is None and not request.query_params.get('record_id'):
        raise ValueError('正文导出必须指定单次执行')
    now = local_time()
    stats = new_metrics()
    groups = {name: {} for name in GROUP_FIELDS}
    report_file = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode='w+b')

    def write(value) -> None:
        report_file.write(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8'))

    archived_daily_rows = []
    if observation is None and not include_content:
        for drow in filtered_daily(request).order_by('day', 'agent_key', 'task_key', 'purpose').values(*DAILY_REPORT_FIELDS).iterator(chunk_size=1000):
            entry = dict(drow)
            entry['day'] = entry['day'].isoformat()
            entry['last_at'] = local_time(entry['last_at']).isoformat() if entry['last_at'] else None
            archived_daily_rows.append(entry)

    try:
        limitations = [
            '未知用量保留 null，汇总只累加已知值；未采集历史不补估算。',
            ('正文来自本机最近 30 个自然日的快照；未采集、过期或保存失败的正文无法补齐。'
             if include_content else '报告不是服务商账单，不含凭据、提示词或模型响应正文。'),
            '明细及汇总来自同一次遍历；运行中的状态可能在导出后更新。',
            '阶段不等于决策/生成角色，需结合任务代码分析。',
            '独立 Jev 演示未经过正式用量采集，不在此报告范围内。',
        ]
        if archived_daily_rows:
            limitations.append('超过保留期的历史请求已按日归档至 archived_daily，并已计入 summary、by_task 与 by_purpose 汇总。')
        metadata = {
            'format_version': 2 if include_content else 1, 'generated_at': now.isoformat(), 'timezone': 'Asia/Shanghai',
            'filters': effective_filters(request, now),
            'scope': '当前账号可见且符合筛选条件的全部已采集请求，不受页面分页影响',
            'limitations': limitations,
        }
        if include_content:
            metadata.update(include_content=True, order='started_at,id',
                            scope='指定单次执行且符合筛选条件的全部已采集模型请求，按开始时间及请求 ID 排序；不受分页影响')
        if observation is not None:
            metadata.update(scope='执行观测中选中活动的请求快照，按开始时间及请求 ID 排序；不受分页影响',
                            activity_filter=observation['activity_filter'], activity_label=observation['activity_label'])
        content_count = 0
        input_count = output_count = 0
        local_device = current_device_id() if include_content else ''
        report_file.write(b'{"metadata":')
        write(metadata)
        report_file.write(b',"requests":[')
        # 单次查询按批读取，汇总使用导出的同一份请求事实，不再单独聚合查询。
        for row in rows.order_by('started_at', 'id').values(*REPORT_FIELDS, 'device_id').iterator(chunk_size=2000):
            if stats['request_count']:
                report_file.write(b',')
            add_metrics(stats, row)
            for name, fields in GROUP_FIELDS.items():
                key = tuple(row[field] for field in fields)
                group = groups[name].setdefault(key, new_metrics())
                add_metrics(group, row)
            start, end = row['started_at'], row['ended_at']
            if include_content:
                row['sequence'] = stats['request_count']
                row['content'] = request_content(row['id'], start, row['status'], end,
                                                 device_id=row['device_id'], local_device_id=local_device)
                content_count += int(row['content']['available'])
                if observation is not None:
                    content = row['content']
                    content['request_present'] = content.get('request') is not None
                    content['response_present'] = content.get('response') is not None
                    input_count += int(content['request_present'])
                    output_count += int(content['response_present'])
            row.pop('device_id')
            row['elapsed_seconds'] = (end - start).total_seconds() if end and end >= start else None
            row['started_at'] = local_time(start).isoformat()
            row['ended_at'] = local_time(end).isoformat() if end else None
            write(row)
        if observation is not None and stats['request_count'] != observation['expected_request_count']:
            raise ObservationSelectionChanged('观测请求在导出期间发生变化')
        if archived_daily_rows:
            for drow in archived_daily_rows:
                add_daily_metrics(stats, drow)
                for name in ('by_task', 'by_purpose'):
                    key = tuple(drow[field] for field in GROUP_FIELDS[name])
                    group = groups[name].setdefault(key, new_metrics())
                    add_daily_metrics(group, drow)
            report_file.write(b'],"archived_daily":')
            write(archived_daily_rows)
            report_file.write(b',"summary":')
        else:
            report_file.write(b'],"summary":')
        totals = finish(stats)
        if include_content:
            totals.update(content_available_count=content_count,
                          content_unavailable_count=stats['request_count'] - content_count)
        if observation is not None:
            totals.update(request_present_count=input_count, response_present_count=output_count,
                          request_missing_count=stats['request_count'] - input_count,
                          response_missing_count=stats['request_count'] - output_count)
        write(totals)
        for name, fields in GROUP_FIELDS.items():
            report_file.write((',' + json.dumps(name) + ':').encode('utf-8'))
            write([{**dict(zip(fields, key)), **finish(value)}
                   for key, value in sorted(groups[name].items(),
                                            key=lambda item: (-item[1]['total_tokens'], item[0]))])
        report_file.write(b'}')
        report_file.seek(0)
        response = FileResponse(report_file, as_attachment=True,
                                filename=f'agent-token-{"details" if include_content else "usage"}-{now:%Y%m%d-%H%M%S}.json',
                                content_type='application/json; charset=utf-8')
        response['Cache-Control'] = 'no-store'
        return response
    except Exception:
        # 构建失败时关闭临时文件，原异常继续交给现有 HTTP 错误处理。
        report_file.close()
        raise

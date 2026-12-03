import re

from .insight_analysis import SCHEMES, validate_report
from .insight_scope import InsightScope


def validate(data: list):
    from utils.sync_manager import SyncError

    for row in data:
        if row['model'] == 'memos.memoinsightjob':
            raise SyncError('闪念洞察快照包含本机执行数据')
        if row['model'] != 'memos.memoinsight':
            continue
        fields = row['fields']
        try:
            scope = InsightScope(data=fields['scope'])
            count = fields['note_count']
            owner, model = fields['owner_id'], fields['model_id']
            if (
                not re.fullmatch(r'[0-9a-f]{32}', str(row.get('pk', '')))
                or fields['scheme'] not in SCHEMES or not scope.is_valid()
                or not isinstance(owner, str) or not 1 <= len(owner) <= 80
                or not isinstance(model, str) or not 1 <= len(model) <= 40
                or type(count) is not int or count < 1
                or validate_report(fields['result']) != fields['result']
            ):
                raise ValueError('invalid report')
        except (KeyError, TypeError, ValueError) as exc:
            raise SyncError('闪念洞察记录格式无效') from exc

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from utils.drf_utils import get_current_user_identifier
from utils.response_utils import success_result, valid_result
from .import_workbook import MemoWorkbookError, read_memo_workbook
from .models import Memo
from .serializers import MemoSerializer
from .vector_sync import schedule_memo_vector_sync


def prepare_rows(rows, request):
    ready = []
    for row in rows:
        if row.get('status') == 'invalid':
            continue
        serializer = MemoSerializer(data={'content': row['content'], 'tag': row['tag']}, context={'request': request})
        if not serializer.is_valid():
            row.pop('content')
            row.pop('tag')
            messages = [str(error) for errors in serializer.errors.values() for error in errors]
            row.update(status='invalid', message='；'.join(messages))
            continue
        row.update(serializer.validated_data)
        ready.append((row, serializer))

    existing = Memo.objects.filter(
        user_id=get_current_user_identifier(request),
        is_valid=True,
        content__in={row['content'] for row, _ in ready},
    ).values_list('content', 'tag')
    seen = set(existing)
    for row, serializer in ready:
        key = (row['content'], row['tag'])
        row['status'] = 'duplicate' if key in seen else 'ready'
        if row['status'] == 'ready':
            yield serializer
        seen.add(key)


class MemoImportView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]

    def post(self, request, preview=False):
        try:
            rows = read_memo_workbook(request.FILES.get('file'))
        except MemoWorkbookError as exc:
            return valid_result(msg=str(exc), status=400)

        if preview:
            ready_count = len(list(prepare_rows(rows, request)))
            return success_result({
                'rows': rows,
                'ready_count': ready_count,
                'duplicate_count': sum(row['status'] == 'duplicate' for row in rows),
                'invalid_count': sum(row['status'] == 'invalid' for row in rows),
            })

        try:
            row_numbers = {int(value) for value in request.data.getlist('rows')}
        except (TypeError, ValueError):
            return valid_result(msg='预览行号无效，请重新预览。', status=400)
        if not row_numbers:
            return valid_result(msg='请先预览并选择可导入的记录。', status=400)
        rows = [row for row in rows if row['row_number'] in row_numbers]

        with transaction.atomic():
            # Serialize imports for the same account so concurrent retries see committed rows.
            get_user_model().objects.select_for_update().only('pk').get(pk=request.user.pk)
            serializers = list(prepare_rows(rows, request))
            for serializer in reversed(serializers):
                memo = serializer.save()
                schedule_memo_vector_sync(memo.memo_id)

        return success_result({'imported_count': len(serializers), 'skipped_count': len(row_numbers) - len(serializers)})

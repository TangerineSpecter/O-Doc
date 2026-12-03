import type {MemoImportPreview, MemoImportResult, MemoImportRow, MemoItem} from '../types/api/memo';
import {createRequestKey} from '../utils/requestKey';

const sampleRows: MemoImportRow[] = [
    {rowNumber: 2, status: 'ready', content: '从表格导入的第一条闪念。\n正文可以保留换行。', tag: '生活/随想'},
    {rowNumber: 3, status: 'ready', content: '整理一份下次读书时想验证的问题。', tag: ''},
    {rowNumber: 4, status: 'duplicate', content: '整理一份下次读书时想验证的问题。', tag: ''},
    {rowNumber: 5, status: 'invalid', message: '正文不能为空。'},
];

export async function resolveMemoImport(request: Request, preview: boolean, empty: boolean, items: MemoItem[]) {
    const form = await request.formData();
    const file = form.get('file');
    if (!(file instanceof File) || !file.name.toLowerCase().endsWith('.xlsx') || !file.size || file.size > 2 * 1024 * 1024) {
        return Response.json({code: 400, msg: '请选择不超过 2 MB 的 .xlsx 文件。', data: null}, {status: 400});
    }

    const rows = (empty ? [] : sampleRows).map((row): MemoImportRow => {
        if (row.status !== 'ready') return row;
        return items.some(item => item.content === row.content && item.tag === row.tag)
            ? {...row, status: 'duplicate'}
            : row;
    });
    const ready = rows.filter((row): row is Exclude<MemoImportRow, {status: 'invalid'}> => row.status === 'ready');

    if (preview) {
        return {
            rows,
            readyCount: ready.length,
            duplicateCount: rows.filter(row => row.status === 'duplicate').length,
            invalidCount: rows.filter(row => row.status === 'invalid').length,
        } satisfies MemoImportPreview;
    }

    const requestedRows = new Set(form.getAll('rows').map(Number));
    const imported = ready.filter(row => requestedRows.has(row.rowNumber)).map((row): MemoItem => {
        const timestamp = new Date().toISOString();
        return {
            memoId: `local-${createRequestKey()}`,
            content: row.content,
            tag: row.tag,
            isPinned: false,
            creatorType: 'user',
            creatorId: 'local-user',
            userName: '本地演示',
            createdAt: timestamp,
            updatedAt: timestamp,
        };
    });
    items.unshift(...imported);
    return {importedCount: imported.length, skippedCount: requestedRows.size - imported.length} satisfies MemoImportResult;
}

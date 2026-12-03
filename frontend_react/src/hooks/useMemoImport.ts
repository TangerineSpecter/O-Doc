import {useRef, useState} from 'react';
import {importMemos, previewMemoImport} from '../api/memo';
import type {MemoImportPreview, MemoImportResult} from '../types/api/memo';

export function useMemoImport(onImported: (result: MemoImportResult) => void) {
    const [file, setFile] = useState<File | null>(null);
    const [preview, setPreview] = useState<MemoImportPreview | null>(null);
    const [pending, setPending] = useState<'preview' | 'import' | null>(null);
    const [error, setError] = useState('');
    const inFlight = useRef(false);

    async function run(action: 'preview' | 'import', task: () => Promise<void>) {
        if (inFlight.current) return;
        inFlight.current = true;
        setPending(action);
        setError('');
        try {
            await task();
        } catch (failure) {
            setError(failure instanceof Error ? failure.message : '操作失败，请重试。');
        } finally {
            setPending(null);
            inFlight.current = false;
        }
    }

    function chooseFile(selected: File) {
        if (inFlight.current) return;
        setFile(selected);
        setPreview(null);
        if (!selected.name.toLowerCase().endsWith('.xlsx')) {
            setError('请选择 .xlsx 文件。');
            return;
        }
        if (selected.size > 2 * 1024 * 1024) {
            setError('文件大小不能超过 2 MB。');
            return;
        }
        void run('preview', async () => setPreview(await previewMemoImport(selected)));
    }

    function confirm() {
        if (!file || !preview?.readyCount) return;
        const rows = preview.rows.filter(row => row.status === 'ready').map(row => row.rowNumber);
        void run('import', async () => onImported(await importMemos(file, rows)));
    }

    return {file, preview, pending, error, chooseFile, confirm};
}

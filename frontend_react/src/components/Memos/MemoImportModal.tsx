import {useEffect, useRef} from 'react';
import {Download, Loader2, Upload, X} from 'lucide-react';
import {useMemoImport} from '../../hooks/useMemoImport';
import type {MemoImportResult} from '../../types/api/memo';

interface MemoImportModalProps {
    onClose: () => void;
    onImported: (result: MemoImportResult) => void;
}

export default function MemoImportModal({onClose, onImported}: MemoImportModalProps) {
    const dialog = useRef<HTMLDialogElement>(null);
    const input = useRef<HTMLInputElement>(null);
    const {file, preview, pending, error, chooseFile, confirm} = useMemoImport(onImported);

    useEffect(() => {
        const element = dialog.current;
        element?.showModal();
        return () => element?.close();
    }, []);

    return (
        <dialog
            ref={dialog}
            aria-labelledby="memo-import-title"
            data-modal-scroll-lock
            onCancel={event => {
                event.preventDefault();
                if (pending !== 'import') onClose();
            }}
            className="m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-xl overflow-hidden rounded-2xl bg-white text-slate-900 shadow-xl backdrop:bg-slate-950/45"
        >
            <div className="flex max-h-[calc(100dvh-2rem)] flex-col">
                <header className="flex items-center justify-between gap-4 px-5 pt-5">
                    <h2 id="memo-import-title" className="text-lg font-bold">批量导入闪念</h2>
                    <button type="button" aria-label="关闭" onClick={onClose} disabled={pending === 'import'}
                            className="rounded-lg p-2 text-slate-600 hover:bg-slate-100 disabled:opacity-50">
                        <X className="h-4 w-4"/>
                    </button>
                </header>

                <div className="scrollbar-hide min-h-0 space-y-4 overflow-y-auto overscroll-contain px-5 pb-5 pt-2">
                    <p className="text-sm leading-6 text-slate-600">
                        每行一条闪念，正文必填，标签选填。支持 .xlsx，每次最多 500 行、2 MB。
                    </p>
                    <div className="flex flex-wrap items-center gap-3">
                        <button type="button" onClick={() => input.current?.click()} disabled={!!pending}
                                className="inline-flex items-center gap-2 rounded-lg bg-orange-50 px-3 py-2 text-sm font-semibold text-orange-800 hover:bg-orange-100 disabled:opacity-60">
                            <Upload className="h-4 w-4"/>
                            {file ? '更换文件' : '选择文件'}
                        </button>
                        <input ref={input} type="file" accept=".xlsx" aria-label="选择 XLSX 文件" hidden
                               onChange={event => {
                                   const selected = event.currentTarget.files?.[0];
                                   event.currentTarget.value = '';
                                   if (selected) chooseFile(selected);
                               }}/>
                        <a href={import.meta.env.BASE_URL + 'memos-import-template.xlsx'} download="闪念导入模板.xlsx"
                           className="inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100">
                            <Download className="h-4 w-4"/>
                            下载模板
                        </a>
                    </div>

                    {file && <p className="break-all text-sm text-slate-600">{file.name}</p>}
                    {pending && (
                        <p role="status" className="flex items-center gap-2 text-sm text-slate-700">
                            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true"/>
                            {pending === 'preview' ? '正在读取表格…' : '正在导入闪念…'}
                        </p>
                    )}
                    {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p>}
                    {preview && (
                        <section aria-label="导入预览" className="space-y-2">
                            <p role="status" className="text-sm font-medium text-slate-700">
                                {preview.rows.length === 0
                                    ? '表格里没有可预览的数据。请填写正文后重新上传。'
                                    : `可导入 ${preview.readyCount} 条 · 重复 ${preview.duplicateCount} 条 · 错误 ${preview.invalidCount} 条`}
                            </p>
                            {preview.rows.length > 0 && (
                                <ol className="divide-y divide-slate-200 rounded-xl bg-slate-50 px-3">
                                    {preview.rows.map(row => (
                                        <li key={row.rowNumber} className="grid grid-cols-[auto_minmax(0,1fr)] gap-3 py-2.5 text-sm">
                                            <span className="text-slate-600">第 {row.rowNumber} 行</span>
                                            {row.status === 'invalid'
                                                ? <span className="text-red-800">{row.message}</span>
                                                : <div className="min-w-0">
                                                    <p className="line-clamp-3 whitespace-pre-wrap break-words">{row.content}</p>
                                                    {(row.tag || row.status === 'duplicate') && (
                                                        <p className="mt-1 break-words text-xs text-slate-600">
                                                            {[row.tag, row.status === 'duplicate' && '重复，将跳过'].filter(Boolean).join(' · ')}
                                                        </p>
                                                    )}
                                                </div>}
                                        </li>
                                    ))}
                                </ol>
                            )}
                        </section>
                    )}
                </div>

                <footer className="flex flex-wrap justify-end gap-2 border-t border-slate-100 px-5 py-3">
                    <button type="button" onClick={onClose} disabled={pending === 'import'}
                            className="rounded-lg px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50">
                        取消
                    </button>
                    <button type="button" onClick={confirm} disabled={!!pending || !preview?.readyCount}
                            className="rounded-lg bg-orange-700 px-4 py-2 text-sm font-semibold enabled:text-white enabled:hover:bg-orange-800 disabled:bg-slate-200 disabled:text-slate-600">
                        {preview?.readyCount ? `导入 ${preview.readyCount} 条` : '确认导入'}
                    </button>
                </footer>
            </div>
        </dialog>
    );
}

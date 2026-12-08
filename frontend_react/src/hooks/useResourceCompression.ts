import {useRef, useState} from 'react';
import {compressResource} from '../api/resources';
import type {ResourceItem} from '../types/api/resources';

export function useResourceCompression(refresh: () => Promise<void>) {
    const [items, setItems] = useState<ResourceItem[]>([]);
    const [processed, setProcessed] = useState(0);
    const [busy, setBusy] = useState(false);
    const [summary, setSummary] = useState<{compressed: number; saved: number; issues: string[]} | null>(null);
    const pending = useRef(false);

    const open = (selection: ResourceItem[]) => {
        if (pending.current) return;
        setSummary(null);
        setProcessed(0);
        setItems(selection);
    };

    const close = () => {
        if (!pending.current) setItems([]);
    };

    const run = async () => {
        if (pending.current || !items.length) return;
        pending.current = true;
        setBusy(true);
        let compressed = 0;
        let saved = 0;
        let refreshNeeded = false;
        const issues: string[] = [];
        try {
            for (const item of items) {
                try {
                    const result = await compressResource(item.id);
                    if (result.status !== 'skipped') refreshNeeded = true;
                    if (result.status === 'compressed') {
                        compressed += 1;
                        saved += result.compression.originalSize - result.size;
                    } else {
                        const reason = result.status === 'already_compressed' ? '已压缩' : result.reason;
                        issues.push(`${item.name} · ${reason}`);
                    }
                } catch (error) {
                    const message = error instanceof Error ? error.message : '请稍后重试';
                    issues.push(`${item.name} · 压缩失败，${message}`);
                }
                setProcessed(value => value + 1);
            }
            setSummary({compressed, saved, issues});
            if (refreshNeeded) await refresh();
        } finally {
            pending.current = false;
            setBusy(false);
        }
    };

    return {items, processed, busy, summary, open, close, run};
}

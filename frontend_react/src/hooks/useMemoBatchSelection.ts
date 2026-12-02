import {useCallback, useMemo, useState} from 'react';
import {pruneSelectedIds, toggleSelectAllIds} from '../utils/memoFilter';

export function useMemoBatchSelection(visibleIds: string[], validIds: string[]) {
    const [batchMode, setBatchMode] = useState(false);
    const [rawSelectedIds, setRawSelectedIds] = useState<Set<string>>(() => new Set());
    const [batchDeleting, setBatchDeleting] = useState(false);

    const selectedIds = useMemo(
        () => pruneSelectedIds(rawSelectedIds, validIds),
        [rawSelectedIds, validIds],
    );

    const selectedVisibleCount = useMemo(
        () => visibleIds.filter(id => selectedIds.has(id)).length,
        [visibleIds, selectedIds],
    );

    const allVisibleSelected = visibleIds.length > 0 && selectedVisibleCount === visibleIds.length;

    const enterBatchMode = useCallback(() => {
        setBatchMode(true);
        setRawSelectedIds(new Set());
    }, []);

    const exitBatchMode = useCallback(() => {
        setBatchMode(false);
        setRawSelectedIds(new Set());
    }, []);

    const toggleSelect = useCallback((memoId: string) => {
        setRawSelectedIds(prev => {
            const next = new Set(prev);
            if (next.has(memoId)) {
                next.delete(memoId);
            } else {
                next.add(memoId);
            }
            return next;
        });
    }, []);

    const toggleSelectAllVisible = useCallback(() => {
        setRawSelectedIds(prev => toggleSelectAllIds(pruneSelectedIds(prev, validIds), visibleIds));
    }, [validIds, visibleIds]);

    const clearSelection = useCallback(() => {
        setRawSelectedIds(new Set());
    }, []);

    return {
        batchMode,
        selectedIds,
        selectedCount: selectedIds.size,
        allVisibleSelected,
        batchDeleting,
        setBatchDeleting,
        enterBatchMode,
        exitBatchMode,
        toggleSelect,
        toggleSelectAllVisible,
        clearSelection,
    };
}

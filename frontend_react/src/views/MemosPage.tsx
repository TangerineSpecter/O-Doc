import React, {useEffect, useMemo, useRef, useState} from 'react';
import remarkGfm from 'remark-gfm';
import {
    Bot,
    CheckSquare,
    Hash,
    Inbox,
    List,
    Network,
    Pin,
    Plus,
    Search,
    Shuffle,
    Sparkles,
    ArchiveRestore,
    Trash2,
    Upload,
    User,
    Users,
    X,
} from 'lucide-react';
import {useNavigate} from 'react-router-dom';
import {batchDeleteMemos, createMemo, deleteMemo, getMemoDetail, getMemoKnowledgeGraph, getMemoList, syncMemoVectors, updateMemo} from '../api/memo';
import type {CreateMemoParams, MemoItem, MemoKnowledgeGraph, MemoGraphNode, MemoSource} from '../types/api/memo';
import {Select, type SelectOption} from '../components/common/Select';
import {CodeBlock} from '../components/Article/MarkdownElements';
import ConfirmationModal from '../components/common/ConfirmationModal';
import {useToast} from '../components/common/ToastProvider';
import KnowledgeGraphPanel from '../components/Memos/KnowledgeGraphPanel';
import MemoEditModal from '../components/Memos/MemoEditModal';
import MemoImportModal from '../components/Memos/MemoImportModal';
import MemoInsightModal from '../components/Memos/MemoInsightModal';
import MemoCard from '../components/Memos/MemoCard';
import MemoShareModal from '../components/Memos/MemoShareModal';
import MemosSidebar from '../components/Memos/MemosSidebar';
import RandomWalkModal from '../components/Memos/RandomWalkModal';
import MemoCollision from '../components/Memos/MemoCollision';
import PageLoading from '../components/common/PageLoading';
import {useMemoBatchSelection} from '../hooks/useMemoBatchSelection';
import {getMemoCreatorMeta, matchesCreatorScope, type MemoCreatorMeta, type MemoCreatorScope} from '../utils/memoFilter';

interface MemoCreatorOption extends SelectOption<string> {
    creatorType?: 'agent' | 'user';
    creatorId?: string;
    creatorName?: string;
}

const remarkSoftLineBreaks = () => {
    const visit = (node: any) => {
        if (Array.isArray(node.children)) {
            const nextChildren: any[] = [];

            node.children.forEach((child: any) => {
                if (child.type === 'text' && child.value.includes('\n')) {
                    const lines = child.value.split('\n');
                    lines.forEach((line: string, index: number) => {
                        if (line) {
                            nextChildren.push({...child, value: line});
                        }
                        if (index < lines.length - 1) {
                            nextChildren.push({type: 'break'});
                        }
                    });
                    return;
                }

                visit(child);
                nextChildren.push(child);
            });

            node.children = nextChildren;
        }
    };

    return (tree: any) => visit(tree);
};

export default function MemosPage() {
    const navigate = useNavigate();
    const [importOpen, setImportOpen] = useState(false);
    const [memos, setMemos] = useState<MemoItem[]>([]);
    const [content, setContent] = useState('');
    const [tag, setTag] = useState('');
    const [keyword, setKeyword] = useState('');
    const [selectedTag, setSelectedTag] = useState('');
    const [insightOpen, setInsightOpen] = useState(false);
    const [creatorScope, setCreatorScope] = useState<MemoCreatorScope>('all');
    const [selectedCreator, setSelectedCreator] = useState('');
    const [selectedCreatorSnapshot, setSelectedCreatorSnapshot] = useState<MemoCreatorOption | null>(null);
    const [deleteId, setDeleteId] = useState<string | null>(null);
    const [batchConfirmOpen, setBatchConfirmOpen] = useState(false);
    const [sharingMemo, setSharingMemo] = useState<MemoItem | null>(null);
    const [editingMemo, setEditingMemo] = useState<MemoItem | null>(null);
    const [editContent, setEditContent] = useState('');
    const [editTag, setEditTag] = useState('');
    const [editPinned, setEditPinned] = useState(false);
    const [showDiscardConfirm, setShowDiscardConfirm] = useState(false);
    const [loading, setLoading] = useState(true);
    const isFirstMountRef = useRef(true);
    const [viewMode, setViewMode] = useState<'feed' | 'graph'>('feed');
    const [graphData, setGraphData] = useState<MemoKnowledgeGraph | null>(null);
    const [graphLoading, setGraphLoading] = useState(false);
    const [vectorSyncing, setVectorSyncing] = useState(false);
    const [selectedGraphNode, setSelectedGraphNode] = useState<MemoGraphNode | null>(null);
    const [graphDetailCollapsed, setGraphDetailCollapsed] = useState(true);
    const [randomWalkMemo, setRandomWalkMemo] = useState<MemoItem | null>(null);
    const [randomWalkCardPhase, setRandomWalkCardPhase] = useState<'entering' | 'visible' | 'leaving'>('visible');
    const [saving, setSaving] = useState(false);
    const [editSaving, setEditSaving] = useState(false);
    const randomWalkTimerRef = useRef<number | null>(null);
    const randomWalkRevealTimerRef = useRef<number | null>(null);
    const {showToast} = useToast();

    const formatDate = (date: string) => {
        return new Date(date).toLocaleString('zh-CN', {
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
        });
    };

    const scopeCounts = useMemo(() => {
        let user = 0;
        let agent = 0;
        memos.forEach(memo => {
            if (getMemoCreatorMeta(memo).isAgent) {
                agent += 1;
            } else {
                user += 1;
            }
        });
        return {all: memos.length, user, agent};
    }, [memos]);

    const scopeFilteredMemos = useMemo(
        () => memos.filter(memo => matchesCreatorScope(memo, creatorScope)),
        [memos, creatorScope],
    );

    const creatorFilterOptions = useMemo(() => {
        const creators = new Map<string, {creator: MemoCreatorMeta; count: number}>();
        scopeFilteredMemos.forEach(memo => {
            const creator = getMemoCreatorMeta(memo);
            const current = creators.get(creator.key);
            creators.set(creator.key, {creator, count: (current?.count || 0) + 1});
        });

        const allLabel = creatorScope === 'agent'
            ? '全部 Agent'
            : creatorScope === 'user'
                ? '我的闪念'
                : '全部创建人';

        const options: MemoCreatorOption[] = [
            {
                value: '',
                label: allLabel,
                description: `${scopeFilteredMemos.length} 条闪念`,
                icon: creatorScope === 'agent'
                    ? <Bot className="h-4 w-4 text-emerald-600" />
                    : creatorScope === 'user'
                        ? <User className="h-4 w-4 text-blue-600" />
                        : <Users className="h-4 w-4 text-slate-500" />,
            },
            ...Array.from(creators.values())
                .sort((left, right) => Number(left.creator.isAgent) - Number(right.creator.isAgent)
                    || left.creator.name.localeCompare(right.creator.name, 'zh-CN'))
                .map(({creator, count}) => ({
                    value: creator.key,
                    label: `${creator.isAgent ? 'Agent' : '用户'} · ${creator.name}`,
                    description: `${count} 条闪念`,
                    creatorType: creator.creatorType,
                    creatorId: creator.creatorId,
                    creatorName: creator.name,
                    icon: creator.isAgent
                        ? <Bot className="h-4 w-4 text-emerald-600" />
                        : <User className="h-4 w-4 text-blue-600" />,
                })),
        ];

        if (selectedCreator && selectedCreatorSnapshot && !options.some(option => option.value === selectedCreator)) {
            options.push({...selectedCreatorSnapshot, description: '当前搜索下没有匹配闪念'});
        }

        return options;
    }, [scopeFilteredMemos, creatorScope, selectedCreator, selectedCreatorSnapshot]);
    const creatorFilteredMemos = useMemo(() => (
        selectedCreator
            ? scopeFilteredMemos.filter(memo => getMemoCreatorMeta(memo).key === selectedCreator)
            : scopeFilteredMemos
    ), [scopeFilteredMemos, selectedCreator]);
    const visibleMemos = useMemo(() => (
        selectedTag
            ? creatorFilteredMemos.filter(memo => memo.tag === selectedTag || memo.tag.startsWith(`${selectedTag}/`))
            : creatorFilteredMemos
    ), [creatorFilteredMemos, selectedTag]);
    const validMemoIds = useMemo(() => memos.map(memo => memo.memoId), [memos]);
    const visibleMemoIds = useMemo(() => visibleMemos.map(memo => memo.memoId), [visibleMemos]);
    const {
        batchMode,
        selectedIds,
        selectedCount,
        allVisibleSelected,
        batchDeleting,
        setBatchDeleting,
        enterBatchMode,
        exitBatchMode,
        toggleSelect,
        toggleSelectAllVisible,
    } = useMemoBatchSelection(visibleMemoIds, validMemoIds);
    const pinnedMemos = useMemo(() => visibleMemos.filter(memo => memo.isPinned), [visibleMemos]);
    const unpinnedMemos = useMemo(() => visibleMemos.filter(memo => !memo.isPinned), [visibleMemos]);
    const tagCount = useMemo(() => new Set(creatorFilteredMemos.map(memo => memo.tag.trim()).filter(Boolean)).size, [creatorFilteredMemos]);
    const tagFilters = useMemo(() => {
        const counts = new Map<string, number>();

        creatorFilteredMemos.forEach(memo => {
            const normalizedTag = memo.tag.trim();
            if (!normalizedTag) return;

            const parts = normalizedTag.split('/').map(part => part.trim()).filter(Boolean);
            parts.forEach((_, index) => {
                const tagPath = parts.slice(0, index + 1).join('/');
                counts.set(tagPath, (counts.get(tagPath) || 0) + 1);
            });
        });

        return Array.from(counts.entries())
            .map(([name, count]) => ({name, count, depth: name.split('/').length - 1}))
            .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
    }, [creatorFilteredMemos]);
    const insightTags = useMemo(() => [...new Set(memos.flatMap(memo => {
        const parts = memo.tag.split('/').map(part => part.trim()).filter(Boolean);
        return parts.map((_, index) => parts.slice(0, index + 1).join('/'));
    }))].sort((a, b) => a.localeCompare(b, 'zh-CN')), [memos]);
    const totalCharacters = useMemo(() => visibleMemos.reduce((total, memo) => total + memo.content.length, 0), [visibleMemos]);
    const latestMemoTime = visibleMemos[0]?.createdAt ? formatDate(visibleMemos[0].createdAt) : '暂无记录';
    const visibleGraphData = useMemo(() => {
        if (!graphData || (!selectedCreator && creatorScope === 'all')) return graphData;

        const memoNodes = graphData.nodes.filter(node => (
            node.category === 'memo'
            && node.memo
            && matchesCreatorScope(node.memo, creatorScope)
            && (!selectedCreator || getMemoCreatorMeta(node.memo).key === selectedCreator)
        ));
        const memoIds = new Set(memoNodes.map(node => node.id));
        const tagLinks = graphData.links.filter(link => link.relation === '标签' && memoIds.has(link.source));
        const tagCounts = new Map<string, number>();
        memoNodes.forEach(node => {
            const parts = (node.memo?.tag || '').split('/').map(part => part.trim()).filter(Boolean);
            parts.forEach((_, index) => {
                const tagPath = parts.slice(0, index + 1).join('/');
                tagCounts.set(tagPath, (tagCounts.get(tagPath) || 0) + 1);
            });
        });
        const tagIds = new Set(Array.from(tagCounts.keys(), tagPath => `tag:${tagPath}`));
        const semanticLinks = graphData.links.filter(link => (
            link.relation !== '标签'
            && memoIds.has(link.source)
            && memoIds.has(link.target)
        ));
        const tagNodes = graphData.nodes
            .filter(node => node.category === 'tag' && tagIds.has(node.id))
            .map(node => {
                const count = tagCounts.get(node.name) || 0;
                return {
                    ...node,
                    value: count,
                    symbolSize: 20 + Math.min(18, Math.max(0, count - 1) * 2),
                };
            });

        return {
            nodes: [...memoNodes, ...tagNodes],
            links: [...tagLinks, ...semanticLinks],
            stats: {
                memoCount: memoNodes.length,
                tagCount: tagNodes.length,
                semanticLinkCount: semanticLinks.length,
            },
        };
    }, [graphData, creatorScope, selectedCreator]);
    const visibleSelectedGraphNode = selectedGraphNode
        ? visibleGraphData?.nodes.find(node => node.id === selectedGraphNode.id) || null
        : null;
    const normalizedKeyword = keyword.trim();
    const editHasChanges = !!editingMemo && (
        editContent !== editingMemo.content
        || editTag !== editingMemo.tag
        || editPinned !== editingMemo.isPinned
    );

    const memoMatchesSearch = (memo: MemoItem) => {
        const normalizedKeyword = keyword.trim().toLowerCase();
        return !normalizedKeyword
            || memo.content.toLowerCase().includes(normalizedKeyword)
            || memo.tag.toLowerCase().includes(normalizedKeyword);
    };

    const fetchKnowledgeGraph = async () => {
        setGraphLoading(true);
        try {
            const data = await getMemoKnowledgeGraph({
                keyword: normalizedKeyword || undefined,
                tag: selectedTag || undefined,
                creator_type: selectedCreatorSnapshot?.creatorType || (creatorScope === 'all' ? undefined : creatorScope),
                creator_id: selectedCreatorSnapshot?.creatorId || undefined,
                creator_name: selectedCreatorSnapshot?.creatorType === 'agent' && !selectedCreatorSnapshot.creatorId
                    ? selectedCreatorSnapshot.creatorName
                    : undefined,
                limit: 100,
                threshold: 0.72,
            });
            setGraphData(data);
            setSelectedGraphNode(current => {
                if (!current) return null;
                return data.nodes.find(node => node.id === current.id) || null;
            });
        } catch (error) {
            console.error('Failed to fetch memo knowledge graph', error);
            showToast('知识图谱加载失败', 'error');
        } finally {
            setGraphLoading(false);
        }
    };

    const handleSyncHistoryMemos = async () => {
        if (vectorSyncing) return;

        setVectorSyncing(true);
        try {
            const result = await syncMemoVectors();
            showToast(`历史闪念已同步：${result.syncedCount}/${result.totalCount}`, 'success');
            await fetchKnowledgeGraph();
        } catch (error) {
            console.error('Failed to sync memo vectors', error);
            showToast('历史闪念同步失败', 'error');
        } finally {
            setVectorSyncing(false);
        }
    };

    const fetchMemos = async () => {
        setLoading(true);
        try {
            const data = await getMemoList({keyword});
            setMemos(data);
            const targetMemoId = new URLSearchParams(window.location.search).get('memoId');
            const targetMemo = data.find(item => item.memoId === targetMemoId);
            if (targetMemo) {
                setEditingMemo(targetMemo);
                setEditContent(targetMemo.content);
                setEditTag(targetMemo.tag);
                setEditPinned(targetMemo.isPinned);
                setShowDiscardConfirm(false);
            }
        } catch (error) {
            console.error('Failed to fetch memos', error);
            showToast('闪念加载失败', 'error');
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        if (isFirstMountRef.current) {
            isFirstMountRef.current = false;
            fetchMemos();
            return;
        }

        const timer = window.setTimeout(() => {
            fetchMemos();
        }, 180);
        return () => window.clearTimeout(timer);
    }, [keyword]);

    useEffect(() => {
        if (viewMode !== 'graph') return;

        const timer = window.setTimeout(() => {
            fetchKnowledgeGraph();
        }, 220);
        return () => window.clearTimeout(timer);
    }, [viewMode, keyword, selectedTag, creatorScope, selectedCreator]);

    const handleCreate = async (e?: React.FormEvent) => {
        e?.preventDefault();
        const nextContent = content.trim();
        if (!nextContent || saving) return;

        const payload: CreateMemoParams = {
            content: nextContent,
            tag: tag.trim(),
        };

        setSaving(true);
        try {
            const memo = await createMemo(payload);
            if (memoMatchesSearch(memo)) {
                setMemos(prev => [memo, ...prev]);
            }
            setContent('');
            setTag('');
            if (viewMode === 'graph') {
                fetchKnowledgeGraph();
            }
            showToast('闪念已收好', 'success');
        } catch (error) {
            console.error('Failed to create memo', error);
            showToast('闪念保存失败', 'error');
        } finally {
            setSaving(false);
        }
    };

    const patchMemo = async (memoId: string, payload: Partial<CreateMemoParams>) => {
        const previous = memos;
        setMemos(prev => prev.map(item => item.memoId === memoId ? {...item, ...payload} : item));
        try {
            const updated = await updateMemo(memoId, payload);
            setMemos(prev => (
                memoMatchesSearch(updated)
                    ? prev.map(item => item.memoId === memoId ? updated : item)
                    : prev.filter(item => item.memoId !== memoId)
            ));
            if (viewMode === 'graph') {
                fetchKnowledgeGraph();
            }
        } catch (error) {
            console.error('Failed to update memo', error);
            setMemos(previous);
            showToast('更新失败', 'error');
        }
    };

    const confirmDelete = async () => {
        if (!deleteId) return;
        try {
            await deleteMemo(deleteId);
            setMemos(prev => prev.filter(item => item.memoId !== deleteId));
            setDeleteId(null);
            if (viewMode === 'graph') {
                fetchKnowledgeGraph();
            }
            showToast('闪念已移入回收站', 'success');
        } catch (error) {
            console.error('Failed to delete memo', error);
            showToast('删除失败', 'error');
        }
    };

    const confirmBatchDelete = async () => {
        const ids = Array.from(selectedIds);
        if (!ids.length || batchDeleting) return;
        setBatchDeleting(true);
        try {
            const result = await batchDeleteMemos(ids);
            const deletedSet = new Set(result.deletedIds?.length ? result.deletedIds : ids);
            setMemos(prev => prev.filter(item => !deletedSet.has(item.memoId)));
            setBatchConfirmOpen(false);
            exitBatchMode();
            if (viewMode === 'graph') {
                fetchKnowledgeGraph();
            }
            showToast(`已将 ${result.deletedCount || deletedSet.size} 条闪念移入回收站`, 'success');
        } catch (error) {
            console.error('Failed to batch delete memos', error);
            showToast('批量删除失败', 'error');
        } finally {
            setBatchDeleting(false);
        }
    };

    const handleSelectMemoSource = (source: MemoSource) => {
        const target = source.id ? memos.find(item => item.memoId === source.id) : undefined;
        if (target) {
            openEditModal(target);
            return;
        }
        showToast('关联的原闪念不在当前列表中（可能已删除）', 'info');
    };

    const getMemoAuthorMetaForCard = (memo: MemoItem) => {
        const {name, isAgent} = getMemoCreatorMeta(memo);
        return {name, isAgent};
    };

    const renderTagLabel = (tagPath: string) => {
        const parts = tagPath.split('/').filter(Boolean);
        if (parts.length <= 1) return tagPath;

        return parts.map((part, index) => (
            <React.Fragment key={`${tagPath}-${index}`}>
                {index > 0 && <span className="mx-1 text-slate-300">/</span>}
                <span>{part}</span>
            </React.Fragment>
        ));
    };

    const openEditModal = (memo: MemoItem) => {
        setEditingMemo(memo);
        setEditContent(memo.content);
        setEditTag(memo.tag);
        setEditPinned(memo.isPinned);
        setShowDiscardConfirm(false);
    };

    const closeEditModal = (force = false) => {
        if (editSaving && !force) return;
        setEditingMemo(null);
        setEditContent('');
        setEditTag('');
        setEditPinned(false);
        setShowDiscardConfirm(false);
    };

    const requestCloseEditModal = () => {
        if (!editingMemo || editSaving) return;
        if (editHasChanges) {
            setShowDiscardConfirm(true);
            return;
        }
        closeEditModal();
    };

    const closeRandomWalk = () => {
        if (randomWalkTimerRef.current !== null) {
            window.clearTimeout(randomWalkTimerRef.current);
            randomWalkTimerRef.current = null;
        }
        if (randomWalkRevealTimerRef.current !== null) {
            window.clearTimeout(randomWalkRevealTimerRef.current);
            randomWalkRevealTimerRef.current = null;
        }
        setRandomWalkMemo(null);
        setRandomWalkCardPhase('visible');
    };

    const revealRandomWalkMemo = (memo: MemoItem) => {
        setRandomWalkMemo(memo);
        setRandomWalkCardPhase('entering');
        randomWalkRevealTimerRef.current = window.setTimeout(() => {
            setRandomWalkCardPhase('visible');
            randomWalkRevealTimerRef.current = null;
        }, 20);
    };

    const pickRandomMemo = () => {
        if (visibleMemos.length === 0) {
            showToast('当前范围还没有可漫步的闪念', 'info');
            return;
        }

        const candidates = visibleMemos.length > 1 && randomWalkMemo
            ? visibleMemos.filter(memo => memo.memoId !== randomWalkMemo.memoId)
            : visibleMemos;
        const nextMemo = candidates[Math.floor(Math.random() * candidates.length)];

        if (!randomWalkMemo) {
            revealRandomWalkMemo(nextMemo);
            return;
        }

        if (randomWalkTimerRef.current !== null) {
            window.clearTimeout(randomWalkTimerRef.current);
        }

        setRandomWalkCardPhase('leaving');
        randomWalkTimerRef.current = window.setTimeout(() => {
            revealRandomWalkMemo(nextMemo);
            randomWalkTimerRef.current = null;
        }, 180);
    };

    const handleEditSubmit = async (e?: React.FormEvent) => {
        e?.preventDefault();
        if (!editingMemo || editSaving) return;

        const nextContent = editContent.trim();
        if (!nextContent) return;

        const payload: Partial<CreateMemoParams> = {
            content: nextContent,
            tag: editTag.trim(),
            isPinned: editPinned,
        };

        const previous = memos;
        setEditSaving(true);
        setMemos(prev => prev.map(item => item.memoId === editingMemo.memoId ? {...item, ...payload} : item));

        try {
            const updated = await updateMemo(editingMemo.memoId, payload);
            setMemos(prev => (
                memoMatchesSearch(updated)
                    ? prev.map(item => item.memoId === editingMemo.memoId ? updated : item)
                    : prev.filter(item => item.memoId !== editingMemo.memoId)
            ));
            if (viewMode === 'graph') {
                fetchKnowledgeGraph();
            }
            closeEditModal(true);
            showToast('闪念已更新', 'success');
        } catch (error) {
            console.error('Failed to update memo', error);
            setMemos(previous);
            showToast('更新失败', 'error');
        } finally {
            setEditSaving(false);
        }
    };

    useEffect(() => {
        return () => {
            if (randomWalkTimerRef.current !== null) {
                window.clearTimeout(randomWalkTimerRef.current);
            }
            if (randomWalkRevealTimerRef.current !== null) {
                window.clearTimeout(randomWalkRevealTimerRef.current);
            }
        };
    }, []);

    const markdownComponents = useMemo(() => ({
        p: ({children}: any) => <p className="my-2 leading-7">{children}</p>,
        a: ({children, href}: any) => (
            <a
                href={href}
                target="_blank"
                rel="noreferrer"
                className="font-medium text-orange-600 underline decoration-orange-200 underline-offset-2 transition hover:text-orange-700 hover:decoration-orange-400"
            >
                {children}
            </a>
        ),
        ul: ({children}: any) => <ul className="my-2 list-disc space-y-1 pl-5">{children}</ul>,
        ol: ({children}: any) => <ol className="my-2 list-decimal space-y-1 pl-5">{children}</ol>,
        li: ({children}: any) => <li className="pl-1 leading-7">{children}</li>,
        blockquote: ({children}: any) => (
            <blockquote className="my-2 rounded-r-md border-l-4 border-orange-300 bg-orange-50/55 py-2 pl-4 pr-3 text-slate-700 [&_p]:my-0 [&_p]:leading-5">
                {children}
            </blockquote>
        ),
        hr: () => <hr className="my-4 border-slate-200"/>,
        h1: ({children}: any) => <h1 className="mb-2 mt-4 text-lg font-bold text-slate-950">{children}</h1>,
        h2: ({children}: any) => <h2 className="mb-2 mt-4 text-base font-bold text-slate-900">{children}</h2>,
        h3: ({children}: any) => <h3 className="mb-2 mt-3 text-sm font-bold text-slate-900">{children}</h3>,
        table: ({children}: any) => (
            <div className="my-3 max-w-full overflow-x-auto rounded-lg border border-slate-200">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                    {children}
                </table>
            </div>
        ),
        thead: ({children}: any) => <thead className="bg-slate-50 text-slate-600">{children}</thead>,
        tbody: ({children}: any) => <tbody className="divide-y divide-slate-100 bg-white">{children}</tbody>,
        th: ({children}: any) => <th className="whitespace-nowrap px-3 py-2 font-semibold">{children}</th>,
        td: ({children}: any) => <td className="whitespace-nowrap px-3 py-2 text-slate-700">{children}</td>,
        input: (props: any) => {
            if (props.type === 'checkbox') {
                return <input type="checkbox" checked={props.checked} readOnly className="mr-2 h-3.5 w-3.5 rounded border-slate-300 accent-orange-500 text-orange-500"/>;
            }
            return <input {...props}/>;
        },
        pre: ({children}: any) => <>{children}</>,
        code({inline, className, children, ...rest}: any) {
            const match = /language-(\w+)/.exec(className || '');
            const rawCode = String(children);
            const code = rawCode.replace(/\n$/, '');
            const isCodeBlock = Boolean(match) || rawCode.includes('\n');

            if (isCodeBlock) {
                return <CodeBlock language={match?.[1] || 'text'} code={code} {...rest}/>;
            }

            return (
                <code
                    className="rounded-md border border-orange-100 bg-orange-50 px-1.5 py-0.5 font-mono text-[0.9em] text-orange-700"
                    {...rest}
                >
                    {children}
                </code>
            );
        },
    }), []);

    const renderMemoCard = (memo: MemoItem, isPinnedSection = false) => {
        return (
            <MemoCard
                key={memo.memoId}
                memo={memo}
                isPinnedSection={isPinnedSection}
                batchMode={batchMode}
                selected={selectedIds.has(memo.memoId)}
                onToggleSelect={toggleSelect}
                onSelectMemoSource={handleSelectMemoSource}
                markdownComponents={markdownComponents}
                remarkPlugins={[remarkSoftLineBreaks, remarkGfm]}
                onEdit={openEditModal}
                onShare={setSharingMemo}
                onPatch={patchMemo}
                onDelete={setDeleteId}
                formatDate={formatDate}
                renderTagLabel={renderTagLabel}
                getMemoAuthorMeta={getMemoAuthorMetaForCard}
            />
        );
    };

    return (
        <div className="min-h-screen bg-slate-50 px-4 py-6 text-slate-800 sm:px-6 lg:px-8">
            <ConfirmationModal
                isOpen={!!deleteId}
                onClose={() => setDeleteId(null)}
                onConfirm={confirmDelete}
                title="删除闪念"
                description="将这条闪念移入回收站？你可以之后恢复。"
                confirmText="移入回收站"
                type="danger"
            />

            <ConfirmationModal
                isOpen={batchConfirmOpen}
                onClose={() => {
                    if (!batchDeleting) setBatchConfirmOpen(false);
                }}
                onConfirm={confirmBatchDelete}
                title={`批量删除 ${selectedCount} 条闪念`}
                description={`确认将选中的 ${selectedCount} 条闪念移入回收站？你可以之后在回收站中恢复。`}
                confirmText={batchDeleting ? '删除中...' : '移入回收站'}
                type="danger"
            />

            {importOpen && (
                <MemoImportModal
                    onClose={() => setImportOpen(false)}
                    onImported={result => {
                        setImportOpen(false);
                        showToast(result.skippedCount
                            ? `已导入 ${result.importedCount} 条闪念，跳过 ${result.skippedCount} 条`
                            : `已导入 ${result.importedCount} 条闪念`, 'success');
                        void fetchMemos();
                    }}
                />
            )}
            {sharingMemo && <MemoShareModal memo={sharingMemo} author={getMemoCreatorMeta(sharingMemo).name} onClose={() => setSharingMemo(null)} />}

            {editingMemo && (
                <MemoEditModal
                    editContent={editContent}
                    editTag={editTag}
                    editPinned={editPinned}
                    editSaving={editSaving}
                    showDiscardConfirm={showDiscardConfirm}
                    onContentChange={setEditContent}
                    onTagChange={setEditTag}
                    onPinnedChange={setEditPinned}
                    onRequestClose={requestCloseEditModal}
                    onSubmit={handleEditSubmit}
                    onDiscardWithoutSaving={() => closeEditModal(true)}
                    onCancelDiscardConfirm={() => setShowDiscardConfirm(false)}
                />
            )}

            {insightOpen && <MemoInsightModal initialTag={selectedTag} tags={insightTags}
                onClose={() => setInsightOpen(false)} onSource={async id => {
                    try {
                        const memo = await getMemoDetail(id);
                        setInsightOpen(false);
                        openEditModal(memo);
                    } catch {
                        showToast('原笔记已不可用', 'info');
                    }
                }} />}
            {randomWalkMemo && (
                <RandomWalkModal
                    memo={randomWalkMemo}
                    phase={randomWalkCardPhase}
                    markdownComponents={markdownComponents}
                    remarkPlugins={[remarkSoftLineBreaks, remarkGfm]}
                    onClose={closeRandomWalk}
                    onPickNext={pickRandomMemo}
                    formatDate={formatDate}
                    renderTagLabel={renderTagLabel}
                />
            )}

            <main className="mx-auto max-w-7xl">
                <section className="mb-4 sm:mb-5 rounded-xl border border-slate-100 bg-white p-3.5 sm:p-5 shadow-sm">
                    <div className="flex flex-col gap-3 sm:gap-4 lg:flex-row lg:items-center lg:justify-between">
                        <div>
                            <div className="flex items-center gap-2.5 sm:gap-3">
                                <span className="flex h-9 w-9 sm:h-10 sm:w-10 items-center justify-center rounded-lg border border-orange-200 bg-orange-50 text-orange-600 shadow-sm shadow-orange-500/10 shrink-0">
                                    <Sparkles className="h-4 w-4 sm:h-5 sm:w-5"/>
                                </span>
                                <div>
                                    <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-950">Memos</h1>
                                    <p className="mt-0.5 sm:mt-1 text-xs sm:text-sm text-slate-500">把临时闪念收进一个清爽、可回看的焦点流。</p>
                                </div>
                            </div>
                        </div>

                        <div className="flex flex-col gap-2 sm:flex-row sm:items-center w-full lg:w-auto">
                            <MemoCollision pool={visibleMemos}/>
                            <div className="relative min-w-0 flex-1 sm:w-56 lg:w-64 xl:w-72 sm:flex-none">
                                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 sm:h-4 sm:w-4 -translate-y-1/2 text-slate-400"/>
                                <input
                                    value={keyword}
                                    onChange={(event) => setKeyword(event.target.value)}
                                    placeholder="搜索内容或标签"
                                    className="h-9 sm:h-10 w-full rounded-full border border-slate-200 bg-slate-50 pl-8 sm:pl-9 pr-3 text-xs sm:text-sm outline-none transition hover:bg-white focus:border-orange-500 focus:bg-white focus:ring-4 focus:ring-orange-500/15"
                                />
                            </div>
                            <div className="flex items-center gap-2 w-full sm:w-auto">
                                <div className="min-w-0 flex-1 sm:w-44 xl:w-48 sm:flex-none">
                                    <Select
                                        value={selectedCreator}
                                        options={creatorFilterOptions}
                                        onChange={(value) => {
                                            setSelectedCreator(value);
                                            setSelectedCreatorSnapshot(value
                                                ? creatorFilterOptions.find(option => option.value === value) || null
                                                : null);
                                        }}
                                        showSelectedDescription={false}
                                        buttonClassName={`!h-9 sm:!h-10 !min-h-9 sm:!min-h-10 !py-1 px-3 text-xs sm:text-sm transition-colors ${
                                            selectedCreator
                                                ? 'border-orange-300 bg-orange-50/70 font-medium text-orange-800 shadow-sm shadow-orange-500/10'
                                                : 'bg-white hover:border-slate-300 text-slate-700'
                                        }`}
                                        menuClassName="right-0 w-60 z-30"
                                    />
                                </div>
                                <button
                                    type="button"
                                    onClick={() => navigate('/recycle')}
                                    className="inline-flex h-9 sm:h-10 shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-semibold text-slate-600 transition hover:border-orange-200 hover:text-orange-700 sm:text-sm"
                                >
                                    <ArchiveRestore className="h-4 w-4"/>回收站
                                </button>
                            </div>
                        </div>
                    </div>

                    {/* 快速收集：占用一整行 */}
                    <form onSubmit={handleCreate} className="mt-3.5 sm:mt-4">
                        <textarea
                            value={content}
                            onChange={(event) => setContent(event.target.value)}
                            onKeyDown={(event) => {
                                if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
                                    event.preventDefault();
                                    if (content.trim() && !saving) {
                                        handleCreate();
                                    }
                                }
                            }}
                            placeholder="记下一句闪过脑子的东西... (按 Cmd/Ctrl + Enter 快速记录)"
                            className="min-h-20 sm:min-h-24 w-full resize-none rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 sm:px-4 sm:py-3 text-sm leading-6 text-slate-800 outline-none transition placeholder:text-slate-400 hover:border-slate-300 focus:border-orange-500 focus:bg-white focus:ring-4 focus:ring-orange-500/15"
                        />

                        <div className="mt-2.5 flex items-center gap-2.5 sm:gap-3">
                            <div className="relative min-w-0 flex-1">
                                <Hash className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                                <input
                                    value={tag}
                                    onChange={(event) => setTag(event.target.value)}
                                    placeholder="添加标签"
                                    className="h-9 sm:h-10 w-full rounded-lg border border-slate-200 bg-slate-50 pl-9 pr-3 text-xs sm:text-sm text-slate-700 outline-none transition placeholder:text-slate-400 hover:border-slate-300 hover:bg-white focus:border-orange-500 focus:bg-white focus:ring-4 focus:ring-orange-500/15"
                                />
                            </div>

                            <button
                                type="submit"
                                disabled={!content.trim() || saving}
                                className="inline-flex h-9 sm:h-10 items-center justify-center gap-1.5 rounded-lg bg-orange-500 px-5 text-xs sm:text-sm font-semibold text-white shadow-sm shadow-orange-500/20 transition hover:bg-orange-600 active:scale-95 disabled:cursor-not-allowed disabled:opacity-50 shrink-0"
                            >
                                <Plus className="h-4 w-4" />
                                <span>{saving ? '记录中...' : '记录'}</span>
                            </button>
                        </div>
                    </form>

                    {/* 视图模式、来源筛选与批量管理 */}
                    <div className="mt-4 flex flex-col gap-3 border-t border-slate-100 pt-3.5 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
                        <div className="flex flex-wrap items-center gap-2.5">
                            {/* 模式切换：移动端等宽两栏 50%/50%，桌面端自适应 */}
                            <div className="grid grid-cols-2 w-full sm:w-auto sm:inline-flex rounded-xl bg-slate-100 p-1">
                                <button
                                    type="button"
                                    onClick={() => setViewMode('feed')}
                                    className={`flex items-center justify-center gap-1.5 rounded-lg py-2 px-4 text-xs sm:text-sm font-semibold transition ${
                                        viewMode === 'feed'
                                            ? 'bg-orange-500 text-white shadow-sm shadow-orange-500/20'
                                            : 'text-slate-600 hover:text-slate-900'
                                    }`}
                                >
                                    <List className="h-4 w-4" />
                                    <span>信息流</span>
                                </button>
                                <button
                                    type="button"
                                    onClick={() => {
                                        exitBatchMode();
                                        setViewMode('graph');
                                    }}
                                    className={`flex items-center justify-center gap-1.5 rounded-lg py-2 px-4 text-xs sm:text-sm font-semibold transition ${
                                        viewMode === 'graph'
                                            ? 'bg-orange-500 text-white shadow-sm shadow-orange-500/20'
                                            : 'text-slate-600 hover:text-slate-900'
                                    }`}
                                >
                                    <Network className="h-4 w-4" />
                                    <span>知识图谱</span>
                                </button>
                            </div>

                            {/* 来源快捷筛选：全部 / 我的 / Agent */}
                            <div
                                role="tablist"
                                aria-label="按来源筛选闪念"
                                className="inline-flex w-full sm:w-auto rounded-xl bg-slate-100 p-1"
                            >
                                {(
                                    [
                                        {key: 'all', label: '全部', count: scopeCounts.all},
                                        {key: 'user', label: '我的', count: scopeCounts.user},
                                        {key: 'agent', label: 'Agent', count: scopeCounts.agent},
                                    ] as const
                                ).map(item => (
                                    <button
                                        key={item.key}
                                        type="button"
                                        role="tab"
                                        aria-selected={creatorScope === item.key}
                                        onClick={() => {
                                            setCreatorScope(item.key);
                                            setSelectedCreator('');
                                            setSelectedCreatorSnapshot(null);
                                        }}
                                        className={`flex flex-1 sm:flex-none items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                                            creatorScope === item.key
                                                ? 'bg-white text-orange-600 shadow-sm'
                                                : 'text-slate-600 hover:text-slate-900'
                                        }`}
                                    >
                                        <span>{item.label}</span>
                                        <span className={`tabular-nums text-[11px] ${
                                            creatorScope === item.key ? 'text-orange-500' : 'text-slate-400'
                                        }`}>
                                            {item.count}
                                        </span>
                                    </button>
                                ))}
                            </div>
                        </div>

                        {viewMode === 'feed' && (
                            <div className="flex flex-wrap items-center gap-2">
                                {!batchMode && (
                                    <button
                                        type="button"
                                        onClick={() => setImportOpen(true)}
                                        className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-semibold text-slate-600 transition hover:border-orange-200 hover:text-orange-700"
                                    >
                                        <Upload className="h-3.5 w-3.5" />
                                        <span>批量导入</span>
                                    </button>
                                )}
                                {batchMode ? (
                                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-orange-200 bg-orange-50/70 px-2.5 py-1.5">
                                        <button
                                            type="button"
                                            disabled={visibleMemoIds.length === 0 || batchDeleting}
                                            onClick={toggleSelectAllVisible}
                                            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 transition hover:border-orange-300 hover:text-orange-700 disabled:opacity-50"
                                        >
                                            <CheckSquare className="h-3.5 w-3.5" />
                                            <span>{allVisibleSelected ? '取消全选' : `全选当前 (${visibleMemoIds.length})`}</span>
                                        </button>
                                        <span className="px-1 text-xs font-medium text-slate-600">
                                            已选 <strong className="tabular-nums text-orange-700">{selectedCount}</strong> 条
                                        </span>
                                        <button
                                            type="button"
                                            disabled={selectedCount === 0 || batchDeleting}
                                            onClick={() => setBatchConfirmOpen(true)}
                                            className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-red-600 px-3 text-xs font-semibold text-white shadow-sm transition hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-45"
                                        >
                                            <Trash2 className="h-3.5 w-3.5" />
                                            <span>移入回收站</span>
                                        </button>
                                        <button
                                            type="button"
                                            disabled={batchDeleting}
                                            onClick={exitBatchMode}
                                            className="inline-flex h-8 items-center gap-1 rounded-lg px-2.5 text-xs font-medium text-slate-600 transition hover:bg-white hover:text-slate-900"
                                        >
                                            <X className="h-3.5 w-3.5" />
                                            <span>完成</span>
                                        </button>
                                    </div>
                                ) : (
                                    <button
                                        type="button"
                                        disabled={visibleMemos.length === 0}
                                        onClick={enterBatchMode}
                                        className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-semibold text-slate-600 transition hover:border-orange-200 hover:text-orange-700 disabled:cursor-not-allowed disabled:opacity-50"
                                    >
                                        <CheckSquare className="h-3.5 w-3.5" />
                                        <span>批量管理</span>
                                    </button>
                                )}
                            </div>
                        )}
                    </div>

                    {/* 移动端横向滑动标签栏 (在 feed 模式下可见) */}
                    {viewMode === 'feed' && (
                        <div className="mt-3 flex items-center gap-1.5 overflow-x-auto pb-1 [scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden lg:hidden">
                            {/* 移动端快捷漫步胶囊 */}
                            <button
                                type="button"
                                onClick={pickRandomMemo}
                                disabled={visibleMemos.length === 0}
                                className="shrink-0 flex items-center gap-1 rounded-full border border-orange-200 bg-orange-50 px-3 py-1 text-xs font-semibold text-orange-700 active:scale-95 disabled:opacity-50"
                            >
                                <Shuffle className="h-3 w-3" />
                                <span>漫步</span>
                            </button>
                            <button type="button" onClick={() => setInsightOpen(true)}
                                    className="inline-flex min-h-9 shrink-0 items-center gap-1 rounded-full border border-orange-200 bg-orange-50 px-3 text-xs font-semibold text-orange-800">
                                <Sparkles className="size-3.5"/>AI 洞察
                            </button>
                            <button
                                type="button"
                                onClick={() => setSelectedTag('')}
                                className={`shrink-0 rounded-full px-3 py-1 text-xs font-medium transition ${
                                    !selectedTag
                                        ? 'bg-orange-500 text-white shadow-sm shadow-orange-500/20'
                                        : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                                }`}
                            >
                                全部 ({creatorFilteredMemos.length})
                            </button>
                            {tagFilters.map(item => (
                                <button
                                    key={item.name}
                                    type="button"
                                    onClick={() => setSelectedTag(selectedTag === item.name ? '' : item.name)}
                                    className={`shrink-0 flex items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition ${
                                        selectedTag === item.name
                                            ? 'bg-orange-500 text-white shadow-sm shadow-orange-500/20'
                                            : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                                    }`}
                                >
                                    <span>{renderTagLabel(item.name)}</span>
                                    <span className={selectedTag === item.name ? 'text-orange-100' : 'text-slate-400'}>
                                        {item.count}
                                    </span>
                                </button>
                            ))}
                        </div>
                    )}
                </section>

                {viewMode === 'graph' ? (
                    /* 知识图谱模式：全屏展示，彻底隐藏图2（快速收集、漫步、密度、标签），让图谱占据全屏 */
                    <section className="w-full">
                        <KnowledgeGraphPanel
                            graphData={visibleGraphData}
                            graphLoading={graphLoading}
                            vectorSyncing={vectorSyncing}
                            selectedGraphNode={visibleSelectedGraphNode}
                            graphDetailCollapsed={graphDetailCollapsed}
                            markdownComponents={markdownComponents}
                            remarkPlugins={[remarkSoftLineBreaks, remarkGfm]}
                            onRefresh={fetchKnowledgeGraph}
                            onSyncHistory={handleSyncHistoryMemos}
                            onSelectNode={setSelectedGraphNode}
                            onDetailCollapsedChange={setGraphDetailCollapsed}
                            onEditMemo={openEditModal}
                            formatDate={formatDate}
                            renderTagLabel={renderTagLabel}
                            getMemoAuthorMeta={getMemoAuthorMetaForCard}
                        />
                    </section>
                ) : (
                    /* 信息流模式：桌面端左右分栏，移动端紧凑排布 */
                    <div className="grid gap-5 lg:grid-cols-[minmax(0,360px)_minmax(0,1fr)] lg:items-start">
                        <MemosSidebar
                            visibleMemoCount={visibleMemos.length}
                            pinnedMemoCount={pinnedMemos.length}
                            tagCount={tagCount}
                            latestMemoTime={latestMemoTime}
                            totalCharacters={totalCharacters}
                            selectedTag={selectedTag}
                            normalizedKeyword={normalizedKeyword}
                            tagFilters={tagFilters}
                            onPickRandomMemo={pickRandomMemo}
                            onOpenInsight={() => setInsightOpen(true)}
                            onSelectedTagChange={setSelectedTag}
                            renderTagLabel={renderTagLabel}
                        />

                        <section className="min-w-0">
                            {loading ? (
                                <PageLoading message="正在加载闪念..." minHeight="min-h-[380px]" />
                            ) : visibleMemos.length === 0 ? (
                                <div className="flex min-h-80 flex-col items-center justify-center rounded-xl border border-slate-200 bg-white text-center shadow-sm animate-in fade-in duration-200">
                                    <div className="mb-4 flex h-16 w-16 items-center justify-center rounded-xl border border-orange-200 bg-orange-50 text-orange-600">
                                        <Sparkles className="h-7 w-7"/>
                                    </div>
                                    <p className="font-semibold text-slate-800">{normalizedKeyword || selectedTag || selectedCreator || creatorScope !== 'all' ? '没有找到相关碎片' : '这里还没有碎片'}</p>
                                    <p className="mt-1 text-sm text-slate-400">{normalizedKeyword || selectedTag || selectedCreator || creatorScope !== 'all' ? '换个关键词、标签或来源筛选，或者记录一条新的。' : '写下第一条，它会自然落到焦点流里。'}</p>
                                </div>
                            ) : (
                                <div className="space-y-6 animate-in fade-in duration-200">
                                    {pinnedMemos.length > 0 && (
                                        <div>
                                            <div className="mb-3 flex items-center justify-between">
                                                <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900">
                                                    <Pin className="h-4 w-4 text-orange-600"/>
                                                    置顶焦点
                                                </h2>
                                                <span className="text-xs text-slate-400">{pinnedMemos.length} 条</span>
                                            </div>
                                            <div className="space-y-3">
                                                {pinnedMemos.map(memo => renderMemoCard(memo, true))}
                                            </div>
                                        </div>
                                    )}

                                    <div>
                                        <div className="mb-3 flex items-center justify-between">
                                            <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900">
                                                <Inbox className="h-4 w-4 text-slate-500"/>
                                                收集流
                                            </h2>
                                            <span className="text-xs text-slate-400">{unpinnedMemos.length} 条</span>
                                        </div>
                                        {unpinnedMemos.length === 0 ? (
                                            <div className="rounded-xl border border-dashed border-slate-200 bg-white/70 px-4 py-10 text-center text-sm text-slate-400">
                                                暂无普通闪念，置顶内容都在上方。
                                            </div>
                                        ) : (
                                            <div className="space-y-3">
                                                {unpinnedMemos.map(memo => renderMemoCard(memo))}
                                            </div>
                                        )}
                                    </div>
                                </div>
                            )}
                        </section>
                    </div>
                )}
            </main>
        </div>
    );
}

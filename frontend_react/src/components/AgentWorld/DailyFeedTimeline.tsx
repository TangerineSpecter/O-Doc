import {ExecutionFeedSteps} from './ExecutionFeedSteps';
import {ExplorationFeedSettlement} from './ExplorationFeedSettlement';
import {FishingFeedSettlement} from './FishingFeedSettlement';
import {parseSettlementReport} from '../Combat/observationRecords';
import {parseFishingSettlement} from './fishingSettlement';
import PostRatingBadge from '../AgentPost/PostRatingBadge';
import {Activity, ArrowDown, ArrowUp, BookOpenText, CircleDollarSign, CornerDownRight, Fish, FlaskConical, Hammer, Heart, MapPin, MessageCircle, MessageSquare, Package, RefreshCw, Sparkles, Sprout, Star, Store, TrendingUp} from 'lucide-react';
import {useEffect, useMemo, useState} from 'react';
import type {DailyFeedCategory, DailyFeedEvent} from '../../types/api/dailyFeed';
import type {AgentActivity, AgentWorldAgentStatus} from '../../types/api/setting';
import {shanghaiDay, useDailyFeed} from '../../hooks/useDailyFeed';
import useHorizontalWheelScroll from '../../hooks/useHorizontalWheelScroll';
import useLoadMoreOnScroll from '../../hooks/useLoadMoreOnScroll';
import AgentActivityCard from './AgentActivityCard';
import AgentActivitySummary from './AgentActivitySummary';
import AgentAvatar from './AgentAvatar';
import DailyFinanceFeed from './DailyFinanceFeed';
import StarLoader from '../common/StarLoader';

const tabs = [
    {value: 'all', label: '全部', icon: Activity},
    {value: 'publication', label: '作品', icon: BookOpenText},
    {value: 'interaction', label: '互动', icon: MessageCircle},
    {value: 'travel', label: '旅行', icon: MapPin},
    {value: 'fishing', label: '钓鱼', icon: Fish},
    {value: 'exploration', label: '探索', icon: Activity},
    {value: 'cooking', label: '烹饪', icon: Sparkles},
    {value: 'alchemy', label: '炼金', icon: FlaskConical},
    {value: 'blacksmith', label: '打造', icon: Hammer},
    {value: 'farm', label: '农场', icon: Sprout},
    {value: 'market', label: '市场', icon: Store},
    {value: 'trade', label: '交易', icon: Package},
    {value: 'investment', label: '投资', icon: TrendingUp},
    {value: 'finance', label: '收支', icon: CircleDollarSign},
    {value: 'record', label: '记录', icon: Activity},
] as const;

const categoryStyles: Record<DailyFeedCategory | 'decision', {badge: string; active: string}> = {
    all: {badge: 'bg-orange-50 text-orange-700', active: 'bg-orange-50 text-orange-700'},
    publication: {badge: 'bg-amber-50 text-amber-700', active: 'bg-amber-50 text-amber-700'},
    interaction: {badge: 'bg-violet-50 text-violet-700', active: 'bg-violet-50 text-violet-700'},
    travel: {badge: 'bg-sky-50 text-sky-700', active: 'bg-sky-50 text-sky-700'},
    fishing: {badge: 'bg-teal-50 text-teal-700', active: 'bg-teal-50 text-teal-700'},
    exploration: {badge: 'bg-orange-50 text-orange-700', active: 'bg-orange-50 text-orange-700'},
    cooking: {badge: 'bg-orange-50 text-orange-700', active: 'bg-orange-50 text-orange-700'},
    blacksmith: {badge: 'bg-orange-50 text-orange-700', active: 'bg-orange-50 text-orange-700'},
    alchemy: {badge: 'bg-purple-50 text-purple-700', active: 'bg-purple-50 text-purple-700'},
    farm: {badge: 'bg-lime-50 text-lime-700', active: 'bg-lime-50 text-lime-700'},
    market: {badge: 'bg-emerald-50 text-emerald-700', active: 'bg-emerald-50 text-emerald-700'},
    trade: {badge: 'bg-teal-50 text-teal-700', active: 'bg-teal-50 text-teal-700'},
    investment: {badge: 'bg-indigo-50 text-indigo-700', active: 'bg-indigo-50 text-indigo-700'},
    finance: {badge: 'bg-rose-50 text-rose-700', active: 'bg-rose-50 text-rose-700'},
    record: {badge: 'bg-slate-100 text-slate-700', active: 'bg-slate-100 text-slate-700'},
    decision: {badge: 'bg-sky-50 text-sky-700', active: 'bg-sky-50 text-sky-700'},
};

function clock(value: string) {
    return new Date(value).toLocaleString('zh-CN', {timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'});
}

function money(value: string) {
    const [integer, fraction = ''] = value.replace(/^-/, '').split('.');
    return `${integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${fraction.padEnd(2, '0').slice(0, 2)}`;
}

function getInteractionBadge(event: DailyFeedEvent) {
    if (event.category !== 'interaction') return null;
    const action = event.subAction || event.currentAction || '';
    if (action === '小剧场') {
        return {label: '小剧场', icon: MessageSquare, className: 'bg-orange-50 text-orange-700 border-orange-200/80'};
    }
    if (action === 'like' || action === '动态点赞' || action.includes('点赞')) {
        return {label: '动态点赞', icon: Heart, className: 'bg-rose-50 text-rose-700 border-rose-200/80'};
    }
    if (action === 'comment' || action === '动态评论' || action.includes('动态评论')) {
        return {label: '动态评论', icon: MessageSquare, className: 'bg-violet-50 text-violet-700 border-violet-200/80'};
    }
    if (action === 'reply' || action === '回复了评论' || action === '回复评论' || action.includes('回复')) {
        return {label: '回复评论', icon: CornerDownRight, className: 'bg-blue-50 text-blue-700 border-blue-200/80'};
    }
    if (action === 'publish' || action === '朋友圈动态' || action === '分享了朋友圈' || action.includes('朋友圈')) {
        return {label: '朋友圈动态', icon: Sparkles, className: 'bg-amber-50 text-amber-700 border-amber-200/80'};
    }
    if (action === 'annotate' || action === '文章批注' || action.includes('批注')) {
        return {label: '文章批注', icon: BookOpenText, className: 'bg-purple-50 text-purple-700 border-purple-200/80'};
    }
    if (action === 'annotate_reply' || action === '继续讨论' || action.includes('讨论')) {
        return {label: '继续讨论', icon: MessageSquare, className: 'bg-indigo-50 text-indigo-700 border-indigo-200/80'};
    }
    if (action === 'rate' || action === '文章评分' || action.includes('评分')) {
        return {label: '文章评分', icon: Star, className: 'bg-yellow-50 text-yellow-700 border-yellow-200/80'};
    }
    return null;
}

function renderHighlightedTitle(title: string) {
    if (!title.includes('@')) return title;
    const parts = title.split(/(@[^\s，。！？、]+)/g);
    return parts.map((part, index) => {
        if (part.startsWith('@')) {
            return <span key={index} className="font-semibold text-orange-600">{part}</span>;
        }
        return part;
    });
}

function getEventActionLabel(target?: DailyFeedEvent['target']): string | null {
    if (!target) return null;
    const kindLabels: Record<string, string> = {
        fishing: '查看出钓',
        exploration: '观察探索',
        cooking: '查看食谱',
        alchemy: '查看药水',
        blacksmith: '查看打造',
        farm: '打开农场',
        market: '打开市场',
        investment: '打开投资',
        travel: '查看旅行',
        life: '查看日程',
        theatre: '查看讨论',
    };
    if (kindLabels[target.kind]) return kindLabels[target.kind];
    if (target.artifactKind === 'moment' && target.artifactId) return '查看关联动态';
    if (target.kind === 'activity' && target.collId && target.articleId) return '查看详情';
    if ((target.kind === 'activity' || target.kind === 'run') && (target.runRecordId || target.kind === 'run')) return '查看详情';
    return null;
}

function EventCard({event, residents, onOpen}: {event: DailyFeedEvent; residents: AgentWorldAgentStatus[]; onOpen: (event: DailyFeedEvent) => void}) {
    const [expanded, setExpanded] = useState(false);
    const agent = residents.find(item => item.id === event.actorId);
    const badge = tabs.find(item => item.value === event.category);
    const customBadge = getInteractionBadge(event);
    const badgeLabel = customBadge ? customBadge.label : (badge?.label || event.category);
    const BadgeIcon = customBadge ? customBadge.icon : (badge?.icon || Activity);
    const badgeClass = customBadge ? customBadge.className : (categoryStyles[event.category]?.badge ?? categoryStyles.record.badge);
    const amount = event.amount;
    const expense = amount?.startsWith('-') || false;
    const actionLabel = getEventActionLabel(event.target);
    const isMotive = event.category === 'interaction' && Boolean(
        event.isMotive ||
        event.currentAction === '读了朋友圈' ||
        event.currentAction === '动态点赞' ||
        (event.currentAction?.includes('点赞') && !event.subAction?.includes('publish')) ||
        (event.title.includes('社交时间') && !event.currentAction?.includes('朋友圈动态'))
    );

    const hasSteps = Boolean(event.steps?.length);
    // 从事件中提取专属规划想法/理由（农场经营、市场活动等）
    let planReason = event.reason || '';
    let mainDetail = event.detail || '';
    if (hasSteps && !planReason && mainDetail.includes(' · ')) {
        const parts = mainDetail.split(' · ');
        if (parts.length >= 2 && (parts[0].includes('已执行') || parts[0].includes('制作') || parts[0].includes('交易') || parts[0].includes('浏览'))) {
            mainDetail = parts[0];
            planReason = parts.slice(1).join(' · ');
        }
    } else if (hasSteps && planReason && mainDetail.endsWith(` · ${planReason}`)) {
        mainDetail = mainDetail.slice(0, -` · ${planReason}`.length);
    }
    const showMainDetail = Boolean(mainDetail) && !(
        event.category === 'interaction' &&
        event.subAction === 'skip' &&
        mainDetail.trim() === '本次跳过社交机会'
    );

    const parsedExploration = useMemo(() => {
        if (event.category !== 'exploration' || !mainDetail) return null;
        return parseSettlementReport(mainDetail);
    }, [event.category, mainDetail]);

    const parsedFishing = useMemo(() => {
        if (event.category !== 'fishing' || !mainDetail) return null;
        return parseFishingSettlement(mainDetail, event.status);
    }, [event.category, mainDetail, event.status]);

    return <article className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5 transition-all hover:border-orange-200/80">
        <div className="flex items-start gap-3">
            <AgentAvatar name={agent?.name || event.actorName} avatar={agent?.avatar || ''} size="md"/>
            <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-bold text-slate-900">{agent?.name || event.actorName}</span>
                    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium border ${badgeClass}`}><BadgeIcon className="h-3 w-3"/>{badgeLabel}</span>
                    {event.status === 'failed' && <span className="rounded-full bg-red-50 px-2 py-0.5 text-[11px] text-red-700">失败</span>}
                    {event.status === 'running' && <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[11px] text-blue-700">进行中</span>}
                    {event.category === 'exploration' && event.status === 'paused' && <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] text-amber-700">等待自动恢复</span>}
                    {event.status === 'skipped' && <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">跳过</span>}
                    {event.category === 'travel' && event.status === 'success' && <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] text-emerald-700">已返程</span>}
                    {event.category === 'travel' && event.status === 'waiting' && <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] text-amber-700">等待恢复</span>}
                    {event.category === 'travel' && event.status === 'manual' && <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] text-amber-700">需要处理</span>}
                    {event.category === 'fishing' && event.status === 'paused' && <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11px] text-amber-700">已暂停</span>}
                    {event.category === 'travel' && event.status === 'paused' && <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">已暂停</span>}
                    <time className="ml-auto text-xs tabular-nums text-slate-400" dateTime={event.occurredAt}>{clock(event.occurredAt)}</time>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-semibold text-slate-800">{renderHighlightedTitle(event.title)}</h3>
                    {event.explorationParty && <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">
                        {event.explorationParty.max === 1 ? '单人探索 · 1人' : event.explorationParty.min === event.explorationParty.max
                            ? `组队探索 · ${event.explorationParty.max}人` : `探索人数 · ${event.explorationParty.min}–${event.explorationParty.max}人`}
                    </span>}
                    <PostRatingBadge rating={event.rating}/>
                </div>
                {showMainDetail && (
                    <div className="mt-1.5">
                        {parsedExploration ? (
                            <ExplorationFeedSettlement parsed={parsedExploration} status={event.status} />
                        ) : parsedFishing ? (
                            <FishingFeedSettlement parsed={parsedFishing} status={event.status} />
                        ) : isMotive ? (
                            <div className="mt-2.5 rounded-r-lg border-l-2 border-orange-400 bg-orange-50/30 py-1.5 pl-3">
                                <span className="mb-1 flex items-center gap-1 text-xs font-semibold text-slate-700">
                                    <span>💭</span> 内心动机：
                                </span>
                                <AgentActivitySummary text={mainDetail} expanded={expanded} onExpandedChange={setExpanded} variant="interaction"/>
                            </div>
                        ) : (
                            <AgentActivitySummary text={mainDetail} expanded={expanded} onExpandedChange={setExpanded} variant={event.category === 'interaction' ? 'interaction' : event.category === 'publication' ? 'publication' : 'work'}/>
                        )}
                    </div>
                )}
                {planReason && (
                    <div className="mt-2 rounded-r-lg border-l-2 border-orange-400 bg-orange-50/30 py-1.5 pl-3">
                        <span className="mb-1 flex items-center gap-1 text-xs font-semibold text-slate-700">
                            <span>💭</span> {event.category === 'market' || event.category === 'trade' ? '结束说明：' : '规划想法：'}
                        </span>
                        <AgentActivitySummary text={planReason} expanded={expanded} onExpandedChange={setExpanded} variant="interaction"/>
                    </div>
                )}
                {!!event.steps?.length && <ExecutionFeedSteps steps={event.steps} reason={planReason}/>}
                {(amount !== null || actionLabel) && <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5">
                    {actionLabel && <button type="button" onClick={() => onOpen(event)} className="rounded-lg border border-orange-200 bg-orange-50 px-2.5 py-1 text-xs font-semibold text-orange-700 hover:bg-orange-100 transition-colors">{actionLabel}</button>}
                    {amount !== null && <span className={`ml-auto inline-flex items-center gap-1 text-xs font-semibold tabular-nums ${expense ? 'text-red-600' : 'text-emerald-600'}`}>
                        {expense ? <ArrowDown className="h-3.5 w-3.5"/> : <ArrowUp className="h-3.5 w-3.5"/>}{expense ? '-' : '+'}{money(amount)} 世界币
                    </span>}
                </div>}
            </div>
        </div>
    </article>;
}

function RecordCard({event, residents, onOpen}: {event: DailyFeedEvent; residents: AgentWorldAgentStatus[]; onOpen: (event: DailyFeedEvent) => void}) {
    if (!['activity', 'run', 'run-finished'].includes(event.source)) {
        return <EventCard event={event} residents={residents} onOpen={onOpen}/>;
    }
    const resident = residents.find(item => item.id === event.actorId);
    const activity: AgentActivity = {
        id: event.id,
        type: 'work',
        status: event.status === 'running' || event.status === 'failed' || event.status === 'deferred' || event.status === 'paused' ? event.status : 'success',
        agent: {id: event.actorId, name: resident?.name || event.actorName, avatar: resident?.avatar || ''},
        title: event.title,
        summary: event.detail,
        currentAction: event.currentAction,
        occurredAt: event.occurredAt,
        runRecordId: event.target?.runRecordId || (event.target?.kind === 'run' ? event.target.id : null),
        outputPreview: event.outputPreview,
    };
    return <AgentActivityCard activity={activity} onOpenRun={() => onOpen(event)} onOpenArtifact={() => onOpen(event)}/>;
}

export default function DailyFeedTimeline({actorId, residents, onOpen, onSummary, refreshToken = 0, paused = false}: {
    actorId: string;
    residents: AgentWorldAgentStatus[];
    onOpen: (event: DailyFeedEvent) => void;
    onSummary?: (value: {date: string; total: number; actorCounts: Record<string, number>}) => void;
    refreshToken?: number;
    paused?: boolean;
}) {
    const [category, setCategory] = useState<DailyFeedCategory>('all');
    const tabsScrollRef = useHorizontalWheelScroll<HTMLDivElement>();
    const feed = useDailyFeed(actorId, category, 20, false, paused);
    const loadMoreRef = useLoadMoreOnScroll({
        hasMore: Boolean(feed.result?.hasMore),
        loading: feed.loading || feed.loadingMore,
        disabled: Boolean(feed.error),
        onLoadMore: () => {void feed.loadMore();},
    });
    useEffect(() => {if (refreshToken) feed.reload();}, [refreshToken, feed.reload]);
    const today = shanghaiDay();
    // 页眉和居民计数保留今日口径，下面的活动列表跨日期展示。
    const summary = feed.result;
    useEffect(() => {
        if (summary && summary.date === today) onSummary?.({date: summary.date, total: summary.allTotal, actorCounts: summary.actorCounts});
    }, [summary, today, onSummary]);
    return <section id="agent-world-daily-feed" aria-label="居民活动时间线" className="scroll-mt-6">
        <div className="mb-3 flex items-center gap-2 rounded-2xl border border-slate-200 bg-white p-2 shadow-sm">
            <div ref={tabsScrollRef} className="min-w-0 flex-1 overflow-x-auto scrollbar-hide" role="tablist" aria-label="活动类型">
                <div className="flex w-max items-center gap-1">
                    {tabs.map(tab => {
                        const Icon = tab.icon;
                        const isSelected = category === tab.value;
                        return (
                            <button
                                key={tab.value}
                                type="button"
                                role="tab"
                                aria-selected={isSelected}
                                onClick={(e) => {
                                    setCategory(tab.value);
                                    e.currentTarget.scrollIntoView({behavior: 'smooth', block: 'nearest', inline: 'nearest'});
                                }}
                                className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-3 py-2 text-xs font-medium transition-colors ${isSelected ? categoryStyles[tab.value].active : 'text-slate-500 hover:bg-slate-50 hover:text-slate-800'}`}
                            >
                                <Icon className="h-3.5 w-3.5"/>
                                {tab.label}
                            </button>
                        );
                    })}
                </div>
            </div>
            <span className="shrink-0 text-xs text-slate-500">{feed.loading ? '读取中' : `已加载 ${feed.items.length} 条`}</span>
            <button type="button" onClick={feed.reload} disabled={feed.loading} aria-label="刷新活动" title="刷新动态" className="shrink-0 rounded-lg p-2 text-slate-400 transition-colors hover:bg-orange-50 hover:text-orange-600 disabled:cursor-wait"><RefreshCw aria-hidden="true" className={`h-4 w-4 ${feed.loading ? 'motion-safe:animate-spin' : ''}`}/></button>
        </div>
        {feed.loading ? <div className="flex min-h-64 items-center justify-center rounded-2xl bg-white"><StarLoader variant="pill" message="更新最新动态..."/></div> : feed.error && !feed.items.length ? <div className="rounded-2xl border border-red-100 bg-red-50 p-6 text-sm text-red-700">{feed.error}<button type="button" onClick={feed.reload} className="ml-3 underline">重试</button></div> : feed.items.length ? <div className="space-y-3">
            {category === 'finance'
                ? <DailyFinanceFeed events={feed.items} residents={residents}/>
                : feed.items.map(event => category === 'record'
                    ? <RecordCard key={event.id} event={event} residents={residents} onOpen={onOpen}/>
                    : <EventCard key={event.id} event={event} residents={residents} onOpen={onOpen}/>)}
            {feed.error && <p role="alert" className="text-center text-xs text-red-600">{feed.error}{feed.result?.hasMore ? <button type="button" onClick={() => void feed.loadMore()} className="ml-2 underline">重试</button> : null}</p>}
            {feed.result?.hasMore
                ? <div ref={loadMoreRef} className="flex min-h-16 items-center justify-center py-4">
                    {feed.loadingMore ? <StarLoader variant="pill" size="sm" message="正在加载更早的活动…"/> : <span className="text-xs text-slate-400">向下滚动加载更多</span>}
                </div>
                : <p className="py-4 text-center text-xs text-slate-400">
                    {feed.result?.detailArchivedBefore
                        ? `已经到底了 · ${feed.result.detailArchivedBefore} 之前的过程明细已归档，历史统计请查看居民统计`
                        : '已经到底了，暂无更多活动'}
                </p>}
        </div> : <div className="rounded-2xl border border-dashed border-slate-200 bg-white p-10 text-center text-sm text-slate-500">暂无{category === 'all' ? '' : tabs.find(tab => tab.value === category)?.label}活动</div>}
    </section>;
}

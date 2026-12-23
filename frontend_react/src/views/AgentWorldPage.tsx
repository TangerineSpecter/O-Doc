import WorldDialogSuspense from '../components/AgentWorld/WorldDialogSuspense';
import {lazy, useCallback, useEffect, useMemo, useRef, useState} from 'react';
import WorldOrbitLoader from '../components/AgentWorld/WorldOrbitLoader';
import {Activity, BarChart3, Bot, BookOpenText, MessagesSquare, Settings} from 'lucide-react';
import {useNavigate, useSearchParams} from 'react-router-dom';
import DailyFeedTimeline from '../components/AgentWorld/DailyFeedTimeline';
import AgentAttributePanel from '../components/AgentWorld/AgentAttributePanel';
import AgentWorldActionBar from '../components/AgentWorld/AgentWorldActionBar';
import AgentWorldBanner from '../components/AgentWorld/AgentWorldBanner';
import AgentRelationCard from '../components/AgentWorld/AgentRelationCard';
import AgentRunDrawer from '../components/AgentWorld/AgentRunDrawer';
import WorldManagementDialog from '../components/AgentWorld/WorldManagementDialog';
import {AgentResidentsMobileBar, AgentResidentsSidebar} from '../components/AgentWorld/AgentResidentsBar';
import {useAgentRelation} from '../hooks/useAgentRelation';
import {useAgentWorld} from '../hooks/useAgentWorld';
import {useSocialTheatreLatest} from '../hooks/useSocialTheatreLatest';
import type {WorldCatalogSection} from '../components/AgentWorld/WorldCatalogDialog';
import type {DailyFeedEvent} from '../types/api/dailyFeed';
import type {InvestmentSnapshot} from '../hooks/useInvestment';
import type {AgentActivity as AgentActivityData, AgentActivityType} from '../types/api/setting';

const AgentManagementDialog = lazy(() => import('../components/AgentWorld/AgentManagementDialog'));
const ResidentAnalyticsDialog = lazy(() => import('../components/AgentWorld/Analytics/ResidentAnalyticsDialog'));
const SocialTheatreHistoryDialog = lazy(() => import('../components/AgentWorld/SocialTheatreHistoryDialog'));
const TokenUsageDialog = lazy(() => import('../components/TokenUsage/TokenUsageDialog'));
const preloadLifeSchedule = () => import('../components/AgentLife/LifeScheduleDialog');
const preloadMarket = () => import('../components/Market/MarketDialog');
const preloadFarm = () => import('../components/Farm/FarmDialog');
const TournamentPanel = lazy(() => import('../components/Tournament/TournamentPanel'));
const CombatDialog = lazy(() => import('../components/Combat/CombatDialog'));
const CombatObservation = lazy(() => import('../components/Combat/CombatObservation'));
const preloadCatalog = () => import('../components/AgentWorld/WorldCatalogDialog');
const preloadInvestment = () => import('../components/Investment/InvestmentDialog');
const preloadTravel = () => import('../components/AgentWorld/TravelJourneyDialog');
const preloadWorks = () => import('../components/AgentWorld/WorldWorksDialog');
const FishingPanel = lazy(() => import('../components/Fishing/FishingPanel').then(m => ({default: m.FishingPanel})));
const preloadLottery = () => import('../components/Lottery/LotteryPanel');
const LotteryPanel = lazy(() => preloadLottery().then(m => ({default: m.LotteryPanel})));
const preloadBounties = () => import('../components/AgentWorld/BountyBoard/BountyBoard');

const LifeScheduleDialog = lazy(preloadLifeSchedule);
const MarketDialog = lazy(preloadMarket);
const FarmDialog = lazy(preloadFarm);
const MomentsDialog = lazy(() => import('../components/AgentWorld/MomentsDialog'));
const MomentDetailDialog = lazy(() => import('../components/AgentWorld/MomentDetailDialog'));
const WorldCatalogDialog = lazy(preloadCatalog);
const InvestmentDialog = lazy(preloadInvestment);
const TravelJourneyDialog = lazy(preloadTravel);
const WorldWorksDialog = lazy(preloadWorks);
const BountyBoard = lazy(preloadBounties);

export default function AgentWorldPage() {
    const navigate = useNavigate();
    const [analyticsActor, setAnalyticsActor] = useState<string | null>(null);
    const closeAnalytics = useCallback(() => setAnalyticsActor(null), []);
    const [socialTheatreHistoryOpen, setSocialTheatreHistoryOpen] = useState(false);
    const [socialTheatreEventId, setSocialTheatreEventId] = useState('');
    const [usageOpen, setUsageOpen] = useState(false);
    const closeUsage = useCallback(() => setUsageOpen(false), []);
    const [lifeOpen, setLifeOpen] = useState(false);
    const [travelArchiveId, setTravelArchiveId] = useState('');
    const [momentDetailId, setMomentDetailId] = useState<string | null>(null);
    const [feedRefreshToken, setFeedRefreshToken] = useState(0);
    const closeLife = useCallback(() => setLifeOpen(false), []);
    const [investmentOpen, setInvestmentOpen] = useState(false);
    const [feedViewKey, setFeedViewKey] = useState(0);
    const [investmentActorId, setInvestmentActorId] = useState('');
    const investmentCache = useRef<InvestmentSnapshot | null>(null);
    const closeInvestment = useCallback(() => {
        setInvestmentOpen(false);
        setInvestmentActorId('');
    }, []);
    const [marketOpen, setMarketOpen] = useState(false);
    const closeMarket = useCallback(() => setMarketOpen(false), []);
    const [farmOpen, setFarmOpen] = useState(false);
    const closeFarm = useCallback(() => setFarmOpen(false), []);
    const [momentsOpen, setMomentsOpen] = useState(false);
    const [worksOpen, setWorksOpen] = useState(false);
    const closeWorks = useCallback(() => setWorksOpen(false), []);
    const [fishingTripId, setFishingTripId] = useState('');
    const [fishingOpen, setFishingOpen] = useState(false);
    const [lotteryOpen, setLotteryOpen] = useState(false);
    const [tournamentOpen, setTournamentOpen] = useState(false);
    const [bountyOpen, setBountyOpen] = useState(false);
    const [combatOpen,setCombatOpen] = useState(false);
    const [combatActor,setCombatActor] = useState('');
    const [combatExploration,setCombatExploration] = useState('');
    const closeCombat = useCallback(() => {setCombatOpen(false);setCombatActor('');setCombatExploration('');}, []);
    const [catalogSection, setCatalogSection] = useState<WorldCatalogSection>('items');
    const [catalogOpen, setCatalogOpen] = useState(false);
    const closeCatalog = useCallback(() => setCatalogOpen(false), []);
    const [worldManagementOpen, setWorldManagementOpen] = useState(false);
    const [query, setQuery] = useSearchParams();
    const agentManagementOpen = query.get('settings') === 'agents';
    useEffect(() => {
        if (agentManagementOpen && query.get('view') === 'tasks') {
            setWorldManagementOpen(false); setMomentsOpen(false); setFishingOpen(false); setLotteryOpen(false); setTournamentOpen(false);
        }
    }, [agentManagementOpen, query]);
    const openAgentManagement = () => {
        const next = new URLSearchParams(query);
        next.set('settings', 'agents');
        setQuery(next);
    };
    const closeAgentManagement = () => {
        const next = new URLSearchParams(query);
        next.delete('settings');
        next.delete('view');
        setQuery(next, {replace: true});
        void world.reload(true);
        setFeedRefreshToken(value => value + 1);
    };
    const travelQuery = query.get('travel');
    useEffect(() => {
        setTravelArchiveId(travelQuery || '');
    }, [travelQuery]);
    const closeTravel = () => {
        setTravelArchiveId('');
        if (travelQuery) {
            const next = new URLSearchParams(query);
            next.delete('travel');
            setQuery(next, {replace: true});
        }
    };
    const [selectedActivity, setSelectedActivity] = useState<AgentActivityData | null>(null);
    const [panel, setPanel] = useState<'graph' | 'attributes' | null>(null);
    const [relationIncludeDeparted, setRelationIncludeDeparted] = useState(false);
    const anyDialogOpen = analyticsActor !== null || socialTheatreHistoryOpen || usageOpen || lifeOpen
        || Boolean(travelArchiveId) || Boolean(momentDetailId) || investmentOpen || marketOpen || farmOpen
        || momentsOpen || worksOpen || fishingOpen || lotteryOpen || tournamentOpen || bountyOpen
        || combatOpen || Boolean(combatExploration) || catalogOpen || agentManagementOpen
        || worldManagementOpen || panel !== null || Boolean(selectedActivity);
    const world = useAgentWorld(anyDialogOpen);
    const {event: latestTheatreEvent} = useSocialTheatreLatest(feedRefreshToken, anyDialogOpen);
    const openCombat = (actorId: string = world.agentId) => {
        setCombatActor(actorId);
        setPanel(null);
        setCombatOpen(true);
    };
    const [dailySummary, setDailySummary] = useState<{date: string; total: number; actorCounts: Record<string, number>} | null>(null);
    const updateDailySummary = useCallback((value: {date: string; total: number; actorCounts: Record<string, number>}) => setDailySummary(value), []);
    const relation = useAgentRelation(panel !== null, panel === 'graph' && relationIncludeDeparted);

    // 闲暇时预先静默加载弹窗组件 chunk，消除用户点击按钮后的白屏等待与二次跳跃
    useEffect(() => {
        const timer = setTimeout(() => {
            preloadLifeSchedule();
            preloadInvestment();
            preloadCatalog();
            preloadMarket();
            preloadFarm();
            preloadWorks();
        }, 1200);
        return () => clearTimeout(timer);
    }, []);

    const openDailyTarget = useCallback((event: DailyFeedEvent) => {
        const target = event.target;
        if (!target) return;
        if (target.kind === 'theatre') {
            setSocialTheatreEventId(target.id);
            setSocialTheatreHistoryOpen(true);
            return;
        }
        if (target.artifactKind === 'moment' || target.kind === 'moment') {
            if (target.artifactId) {
                setMomentDetailId(target.artifactId);
            } else {
                setMomentsOpen(true);
            }
            return;
        }
        if (target.kind === 'activity' && target.collId && target.articleId) {
            const anchor = target.artifactKind === 'articleComment' ? `#comment-${encodeURIComponent(target.artifactId || '')}` : target.artifactKind === 'articleAnnotation' ? `#annotation-${encodeURIComponent(target.artifactId || '')}` : '';
            navigate(`/article/${target.collId}/${target.articleId}${anchor}`);
        } else if ((target.kind === 'activity' || target.kind === 'run') && (target.runRecordId || target.kind === 'run')) {
            setSelectedActivity({id: event.id, type: 'work' as AgentActivityType, status: event.status as AgentActivityData['status'], agent: {id: event.actorId, name: event.actorName, avatar: ''}, title: event.title, summary: event.detail, occurredAt: event.occurredAt, runRecordId: target.runRecordId || target.id});
        } else if (target.kind === 'travel') setTravelArchiveId(target.id);
        else if (target.kind === 'exploration') {setCombatActor(event.actorId);setCombatOpen(false);setCombatExploration(target.id);}
        else if (target.kind === 'cooking') {setCatalogSection('recipes'); setCatalogOpen(true);}
        else if (target.kind === 'alchemy') {setCatalogSection('alchemy'); setCatalogOpen(true);}
        else if (target.kind === 'blacksmith') {setCatalogSection('blacksmith'); setCatalogOpen(true);}
        else if (target.kind === 'farm') setFarmOpen(true);
        else if (target.kind === 'market') setMarketOpen(true);
        else if (target.kind === 'investment') setInvestmentOpen(true);
        else if (target.kind === 'fishing') {setFishingTripId(target.id); setFishingOpen(true);}
        else if (target.kind === 'life') setLifeOpen(true);
    }, [navigate]);

    const residents = useMemo(
        () => (world.summary?.agents || []).map(agent => ({...agent, todayCount: dailySummary?.actorCounts[agent.id] ?? agent.todayCount})),
        [world.summary?.agents, dailySummary?.actorCounts],
    );

    const analyticsButton = <button type="button" onClick={() => setAnalyticsActor(world.agentId)} className="mt-3 inline-flex w-full items-center justify-center gap-2 rounded-2xl border border-orange-200 bg-orange-50 px-4 py-3 text-xs font-semibold text-orange-700 shadow-sm transition-colors hover:border-orange-300 hover:bg-orange-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-300"><BarChart3 className="h-4 w-4"/>居民数据分析</button>;

    const theatreHistoryButton = <button type="button" onClick={() => {setSocialTheatreEventId('');setSocialTheatreHistoryOpen(true);}} className="mt-3 inline-flex w-full items-center justify-center gap-2 rounded-2xl border border-slate-200 bg-white px-4 py-3 text-xs font-semibold text-slate-700 shadow-sm transition-colors hover:border-orange-300 hover:bg-orange-50 hover:text-orange-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-300"><MessagesSquare className="h-4 w-4 text-orange-500"/>小剧场记录</button>;

    const managementButton = <button type="button" onClick={openAgentManagement} className="mt-3 inline-flex w-full shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-2xl border border-slate-200 bg-white px-4 py-3 text-xs font-semibold text-slate-700 shadow-sm transition-colors hover:border-orange-300 hover:bg-orange-50 hover:text-orange-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-300"><Settings className="h-4 w-4 shrink-0"/>Agent 管理</button>;

    const statsData = [
        {
            label: '今日动态',
            value: dailySummary?.total ?? world.summary?.todayActivityCount ?? 0,
            icon: Activity,
            color: 'text-slate-800',
            iconColor: 'text-sky-500 bg-sky-50',
            dot: false,
        },
        {
            label: '今日作品',
            value: world.summary?.todayWorkCount || 0,
            icon: BookOpenText,
            color: (world.summary?.todayWorkCount || 0) > 0 ? 'text-orange-600' : 'text-slate-800',
            iconColor: 'text-orange-500 bg-orange-50',
            dot: false,
            onClick: () => setWorksOpen(true),
        },
        {
            label: '正在工作',
            value: world.summary?.activeAgentCount || 0,
            icon: Bot,
            color: (world.summary?.activeAgentCount || 0) > 0 ? 'text-emerald-600' : 'text-slate-800',
            iconColor: 'text-emerald-500 bg-emerald-50',
            dot: (world.summary?.activeAgentCount || 0) > 0,
        },
    ] as const;

    return (
        <main className="app-container px-3 py-4 sm:px-6 sm:py-6 lg:px-8">
            <AgentWorldBanner
                stats={statsData}
                theatreEvent={latestTheatreEvent}
                onOpenTheatre={(eventId) => {
                    setSocialTheatreEventId(eventId || '');
                    setSocialTheatreHistoryOpen(true);
                }}
            />

            {/* 卡片下方操作栏：生活玩法单行横滑，支持鼠标滚轮与溢出箭头提示 */}
            <AgentWorldActionBar
                onOpenMoments={() => setMomentsOpen(true)}
                onOpenFarm={() => setFarmOpen(true)}
                onPreloadFarm={preloadFarm}
                onOpenMarket={() => setMarketOpen(true)}
                onPreloadMarket={preloadMarket}
                onOpenInvestment={() => setInvestmentOpen(true)}
                onPreloadInvestment={preloadInvestment}
                onOpenFishing={() => {setFishingTripId(''); setFishingOpen(true);}}
                onOpenLottery={() => setLotteryOpen(true)}
                onPreloadLottery={preloadLottery}
                onOpenTournament={() => setTournamentOpen(true)}
                onOpenLife={() => setLifeOpen(true)}
                onPreloadLife={preloadLifeSchedule}
                onOpenWorks={() => setWorksOpen(true)}
                onPreloadWorks={preloadWorks}
                onOpenBounty={() => setBountyOpen(true)}
                onPreloadBounty={() => void preloadBounties()}
                onOpenCatalog={() => {setCatalogSection('items'); setCatalogOpen(true);}}
                onPreloadCatalog={preloadCatalog}
                onOpenUsage={() => setUsageOpen(true)}
                onOpenWorldManagement={() => setWorldManagementOpen(true)}
                onBackHome={() => navigate('/')}
            />

            {lifeOpen && <WorldDialogSuspense title="居民生活日程" onClose={closeLife} size="extra-wide" fallback={<WorldOrbitLoader title="正在排布居民生活日程" subtitle="读取今日动态流 · 校验行动预留资金"/>}><LifeScheduleDialog onClose={closeLife}/></WorldDialogSuspense>}

            {/* 移动端专属居民状态横滑栏：置顶于动态流上方，内置紧凑操作，消除底部冗余大按钮 (< lg) */}
            <div className="mt-2.5 lg:hidden [&>section]:mb-0">
                <AgentResidentsMobileBar
                    agents={residents}
                    selectedAgentId={world.agentId}
                    onSelectAgent={world.setAgentId}
                    theatreEvent={latestTheatreEvent}
                    onOpenRelation={() => setPanel('graph')}
                    onOpenAttributes={() => setPanel('attributes')}
                    onOpenAnalytics={() => setAnalyticsActor(world.agentId)}
                    onOpenTheatre={() => {
                        setSocialTheatreEventId(latestTheatreEvent?.id || '');
                        setSocialTheatreHistoryOpen(true);
                    }}
                    onOpenManagement={openAgentManagement}
                />
            </div>

            <div className="mt-3.5 grid gap-5 lg:mt-5 lg:grid-cols-[minmax(0,1fr)_280px] min-[1800px]:grid-cols-[minmax(0,1fr)_320px] min-[2200px]:grid-cols-[minmax(0,1fr)_340px]">
                <div className="min-w-0">
                    <DailyFeedTimeline key={feedViewKey} actorId={world.agentId} residents={residents} onOpen={openDailyTarget} onSummary={updateDailySummary} refreshToken={feedRefreshToken} paused={anyDialogOpen}/>
                </div>

                {/* 桌面端常驻侧边栏 (>= lg) */}
                <div className="hidden h-fit lg:sticky lg:top-20 lg:block [&>aside]:static">
                    <AgentResidentsSidebar
                        agents={residents}
                        selectedAgentId={world.agentId}
                        onSelectAgent={world.setAgentId}
                        onOpenRelation={() => setPanel('graph')}
                        onOpenAttributes={() => setPanel('attributes')}
                    />
                    {analyticsButton}
                    {theatreHistoryButton}
                    {managementButton}
                </div>
            </div>
            {analyticsActor !== null && <WorldDialogSuspense title="居民数据分析" onClose={closeAnalytics} size="wide" fallback={<WorldOrbitLoader title="正在打开居民数据分析"/>}><ResidentAnalyticsDialog initialActorId={analyticsActor} initialResidents={residents.map(row => ({id: row.id, name: row.name, avatar: row.avatar || '', departed: false}))} onClose={closeAnalytics}/></WorldDialogSuspense>}
            {socialTheatreHistoryOpen && <WorldDialogSuspense title="小剧场记录" description="查看新闻主题、参与居民和完整群聊内容。" onClose={() => setSocialTheatreHistoryOpen(false)} size="wide" fixedHeight fallback={<WorldOrbitLoader title="正在读取小剧场记录"/>}><SocialTheatreHistoryDialog initialEventId={socialTheatreEventId} onClose={() => setSocialTheatreHistoryOpen(false)} onRelationsChanged={() => {void relation.reload();setFeedRefreshToken(value => value + 1);}}/></WorldDialogSuspense>}
            {panel === 'graph' ? (
                <AgentRelationCard
                    graph={relation.graph}
                    loading={relation.loading}
                    error={relation.error}
                    showDeparted={relationIncludeDeparted}
                    onToggleDeparted={setRelationIncludeDeparted}
                    selectedEdge={relation.selectedEdge}
                    onSelectEdge={relation.setSelectedEdge}
                    onSelectAgent={(agentId) => {
                        world.setAgentId(agentId);
                        setPanel(null);
                    }}
                    onClose={() => setPanel(null)}
                />
            ) : null}
            {panel === 'attributes' ? (
                <AgentAttributePanel
                    graph={relation.graph}
                    loading={relation.loading}
                    error={relation.error}
                    selectedAgentId={world.agentId}
                    onClose={() => setPanel(null)}
                    onViewActivities={(actorId) => {
                        world.setAgentId(actorId);
                        setFeedViewKey(value => value + 1);
                        setPanel(null);
                        requestAnimationFrame(() => document.getElementById('agent-world-daily-feed')?.scrollIntoView({behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'}));
                    }}
                    onOpenCombat={openCombat}
                    onOpenInvestment={(actorId) => {
                        setInvestmentActorId(actorId || world.agentId);
                        setPanel(null);
                        setInvestmentOpen(true);
                    }}
                />
            ) : null}
            {usageOpen && <WorldDialogSuspense title="用量统计" onClose={closeUsage} size="extra-wide" fallback={<WorldOrbitLoader title="正在打开用量统计"/>}><TokenUsageDialog onClose={closeUsage}/></WorldDialogSuspense>}
            {investmentOpen && <WorldDialogSuspense title="股票投资" onClose={closeInvestment} size="extra-wide" fallback={<WorldOrbitLoader title="正在打开投资账户" subtitle="读取持仓与盈亏"/>}><InvestmentDialog onClose={closeInvestment} initialActorId={investmentActorId} cache={investmentCache}/></WorldDialogSuspense>}
            {travelArchiveId && <WorldDialogSuspense title="旅行详情" onClose={closeTravel} manageFocus={false} fallback={<WorldOrbitLoader title="正在调取旅行档案" subtitle="还原行程图层 · 加载旅途见闻与照片"/>}><TravelJourneyDialog key={travelArchiveId} journeyId={travelArchiveId} onClose={closeTravel} onChanged={() => setFeedRefreshToken(value => value + 1)}/></WorldDialogSuspense>}
            {marketOpen && <WorldDialogSuspense title="世界市场 · 集市大厅" onClose={closeMarket} size="wide" fallback={<WorldOrbitLoader title="正在连接世界市场" subtitle="检索集市货架 · 实时计算商品供需物价"/>}><MarketDialog onClose={closeMarket} residents={world.summary?.agents || []}/></WorldDialogSuspense>}
            {farmOpen && <WorldDialogSuspense title="像素农场" onClose={closeFarm} size="wide" manageFocus={false} fallback={<WorldOrbitLoader title="正在铺开像素农场" subtitle="构建地形图块 · 加载农作物生长状态"/>}><FarmDialog initialAgentId={world.agentId} onClose={closeFarm}/></WorldDialogSuspense>}
            {momentsOpen && <WorldDialogSuspense title="朋友圈" size="wide" onClose={() => setMomentsOpen(false)} fallback={<WorldOrbitLoader title="正在读取朋友圈" subtitle="整理生活分享与讨论"/>}><MomentsDialog onClose={() => setMomentsOpen(false)}/></WorldDialogSuspense>}
            {worksOpen && <WorldDialogSuspense title="世界作品" onClose={closeWorks} size="extra-wide" fallback={<WorldOrbitLoader title="正在检索世界作品" subtitle="读取文集文章 · 汇总创作记录"/>}><WorldWorksDialog onClose={closeWorks}/></WorldDialogSuspense>}
            {fishingOpen && <WorldDialogSuspense title="居民钓鱼" onClose={() => setFishingOpen(false)} size="wide" fallback={<WorldOrbitLoader title="正在读取水边见闻"/>}><FishingPanel initialTripId={fishingTripId}/></WorldDialogSuspense>}
            {lotteryOpen && <WorldDialogSuspense title="居民大乐透" onClose={() => setLotteryOpen(false)} size="wide" fallback={<WorldOrbitLoader title="正在读取本期彩票" subtitle="查看奖池 · 开奖与中奖记录"/>}><LotteryPanel residents={residents}/></WorldDialogSuspense>}
            {tournamentOpen && <WorldDialogSuspense title="武道大会" onClose={() => setTournamentOpen(false)} size="extra-wide" fallback={<WorldOrbitLoader title="正在读取大会赛程"/>}><TournamentPanel residents={residents}/></WorldDialogSuspense>}
            {bountyOpen && <WorldDialogSuspense title="悬赏看板" description="发布调研发帖任务，居民自行接单，验收通过后发放世界币。" onClose={() => setBountyOpen(false)} size="wide" fallback={<WorldOrbitLoader title="正在读取悬赏看板" subtitle="加载居民征询顺序 · 校验交付记录"/>}><BountyBoard/></WorldDialogSuspense>}
            {momentDetailId && <WorldDialogSuspense title="朋友圈动态" size="compact" onClose={() => setMomentDetailId(null)} fallback={<WorldOrbitLoader title="正在读取动态" subtitle="加载朋友圈内容与讨论"/>}><MomentDetailDialog momentId={momentDetailId} onClose={() => setMomentDetailId(null)}/></WorldDialogSuspense>}
            {combatOpen && !combatExploration && <WorldDialogSuspense title="冒险与战斗" onClose={closeCombat} size="extra-wide" fallback={<WorldOrbitLoader title="正在打开冒险档案"/>}><CombatDialog residents={world.summary?.agents || []} initialAgentId={combatActor || world.agentId} onObserve={(id,actorId) => {setCombatActor(actorId);setCombatExploration(id);}} onClose={closeCombat}/></WorldDialogSuspense>}
            {combatExploration && <WorldDialogSuspense key={combatExploration} title="探索观察" onClose={() => setCombatExploration('')} size="extra-wide" fallback={<WorldOrbitLoader title="正在读取探索记录"/>}><CombatObservation id={combatExploration} onClose={() => setCombatExploration('')}/></WorldDialogSuspense>}
            {catalogOpen && <WorldDialogSuspense title="世界图鉴" onClose={closeCatalog} size="wide" manageFocus={false} fallback={<WorldOrbitLoader title="正在翻开世界图鉴" subtitle="查阅物品、食谱与冒险资料"/>}><WorldCatalogDialog residents={world.summary?.agents || []} initialAgentId={world.agentId} initialSection={catalogSection} onClose={closeCatalog}/></WorldDialogSuspense>}
            {agentManagementOpen && <WorldDialogSuspense title="Agent 管理" onClose={closeAgentManagement} size="wide" fallback={<WorldOrbitLoader title="正在打开 Agent 管理"/>}><AgentManagementDialog onClose={closeAgentManagement}/></WorldDialogSuspense>}
            {worldManagementOpen && <WorldManagementDialog onClose={() => setWorldManagementOpen(false)} />}
            <AgentRunDrawer
                key={selectedActivity?.runRecordId || selectedActivity?.id || 'closed'}
                activity={selectedActivity}
                onClose={() => setSelectedActivity(null)}
            />
        </main>
    );
}

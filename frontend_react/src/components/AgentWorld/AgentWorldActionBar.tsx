import {useCallback, useEffect, useState} from 'react';
import {
    ArrowLeft,
    BarChart3,
    BookOpenText,
    CalendarDays,
    ChevronLeft,
    ChevronRight,
    ClipboardList,
    Fish,
    MessageCircle,
    Settings,
    Sprout,
    Store,
    Ticket,
    TrendingUp,
    Trophy,
} from 'lucide-react';
import useHorizontalWheelScroll from '../../hooks/useHorizontalWheelScroll';

interface AgentWorldActionBarProps {
    onOpenMoments: () => void;
    onOpenFarm: () => void;
    onPreloadFarm: () => void;
    onOpenMarket: () => void;
    onPreloadMarket: () => void;
    onOpenInvestment: () => void;
    onPreloadInvestment: () => void;
    onOpenFishing: () => void;
    onOpenLottery: () => void;
    onPreloadLottery: () => void;
    onOpenTournament: () => void;
    onOpenLife: () => void;
    onPreloadLife: () => void;
    onOpenWorks: () => void;
    onPreloadWorks: () => void;
    onOpenBounty: () => void;
    onPreloadBounty: () => void;
    onOpenCatalog: () => void;
    onPreloadCatalog: () => void;
    onOpenUsage: () => void;
    onOpenWorldManagement: () => void;
    onBackHome: () => void;
}

const SCROLL_STEP = 260;

export default function AgentWorldActionBar({
    onOpenMoments,
    onOpenFarm,
    onPreloadFarm,
    onOpenMarket,
    onPreloadMarket,
    onOpenInvestment,
    onPreloadInvestment,
    onOpenFishing,
    onOpenLottery,
    onPreloadLottery,
    onOpenTournament,
    onOpenLife,
    onPreloadLife,
    onOpenWorks,
    onPreloadWorks,
    onOpenBounty,
    onPreloadBounty,
    onOpenCatalog,
    onPreloadCatalog,
    onOpenUsage,
    onOpenWorldManagement,
    onBackHome,
}: AgentWorldActionBarProps) {
    const scrollRef = useHorizontalWheelScroll<HTMLDivElement>();
    const [canScrollLeft, setCanScrollLeft] = useState(false);
    const [canScrollRight, setCanScrollRight] = useState(false);

    const updateScrollState = useCallback(() => {
        const el = scrollRef.current;
        if (!el) return;
        setCanScrollLeft(el.scrollLeft > 1);
        setCanScrollRight(el.scrollLeft < el.scrollWidth - el.clientWidth - 1);
    }, [scrollRef]);

    useEffect(() => {
        const el = scrollRef.current;
        if (!el) return;

        updateScrollState();

        el.addEventListener('scroll', updateScrollState, {passive: true});
        window.addEventListener('resize', updateScrollState);

        let resizeObserver: ResizeObserver | null = null;
        if (typeof ResizeObserver !== 'undefined') {
            resizeObserver = new ResizeObserver(updateScrollState);
            resizeObserver.observe(el);
        }

        return () => {
            el.removeEventListener('scroll', updateScrollState);
            window.removeEventListener('resize', updateScrollState);
            resizeObserver?.disconnect();
        };
    }, [scrollRef, updateScrollState]);

    const scrollByStep = (direction: -1 | 1) => {
        scrollRef.current?.scrollBy({left: direction * SCROLL_STEP, behavior: 'smooth'});
    };

    return (
        <div className="mt-2.5 flex items-center gap-2 sm:mt-3.5">
            <div className="hidden sm:flex shrink-0 items-center gap-1.5 text-xs text-slate-500">
                <span className="flex h-2 w-2 rounded-full bg-orange-500 animate-pulse" />
                <span className="font-semibold text-slate-700 whitespace-nowrap">生活世界</span>
                <span className="text-slate-300 hidden md:inline">·</span>
                <span className="text-[11px] text-slate-400 hidden md:inline">实时见证成长轨迹</span>
            </div>

            <div className="relative flex min-w-0 flex-1 items-center">
                {canScrollLeft && (
                    <div className="pointer-events-none absolute inset-y-0 left-0 z-10 flex items-center bg-gradient-to-r from-slate-50 via-slate-50/90 to-transparent pr-5">
                        <button
                            type="button"
                            onClick={() => scrollByStep(-1)}
                            aria-label="向左滚动菜单"
                            className="pointer-events-auto hidden sm:inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-slate-200 bg-white text-slate-500 shadow-xs transition-colors hover:border-orange-300 hover:bg-orange-50 hover:text-orange-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-300"
                        >
                            <ChevronLeft className="h-3.5 w-3.5 shrink-0" />
                        </button>
                    </div>
                )}

                <div
                    ref={scrollRef}
                    className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto scrollbar-hide py-1"
                >
                    <button type="button" onClick={onOpenMoments} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs font-semibold text-rose-600 shadow-2xs transition-all duration-150 hover:border-rose-300 hover:bg-rose-100 hover:shadow-xs active:scale-95"><MessageCircle className="h-3.5 w-3.5 shrink-0"/>朋友圈</button>
                    <button type="button" onClick={onOpenFarm} onMouseEnter={onPreloadFarm} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-lime-200 bg-lime-50 px-2.5 py-1.5 text-xs font-semibold text-lime-700 shadow-2xs transition-all duration-150 hover:border-lime-300 hover:bg-lime-100 hover:shadow-xs active:scale-95"><Sprout className="h-3.5 w-3.5 shrink-0"/>像素农场</button>
                    <button type="button" onClick={onOpenMarket} onMouseEnter={onPreloadMarket} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-xs font-semibold text-emerald-700 shadow-2xs transition-all duration-150 hover:border-emerald-300 hover:bg-emerald-100 hover:shadow-xs active:scale-95"><Store className="h-3.5 w-3.5 shrink-0"/>世界市场</button>
                    <button type="button" onClick={onOpenInvestment} onMouseEnter={onPreloadInvestment} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-orange-200 bg-orange-50 px-2.5 py-1.5 text-xs font-semibold text-orange-700 shadow-2xs transition-all duration-150 hover:border-orange-300 hover:bg-orange-100 hover:shadow-xs active:scale-95"><TrendingUp className="h-3.5 w-3.5 shrink-0"/>股票投资</button>
                    <button type="button" onClick={onOpenFishing} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-teal-200 bg-teal-50 px-2.5 py-1.5 text-xs font-semibold text-teal-700 transition-colors hover:bg-teal-100"><Fish className="h-3.5 w-3.5 shrink-0" aria-hidden="true"/>钓鱼</button>
                    <button type="button" onClick={onOpenLottery} onMouseEnter={onPreloadLottery} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-orange-200 bg-orange-50 px-2.5 py-1.5 text-xs font-semibold text-orange-700 transition-colors hover:bg-orange-100"><Ticket className="h-3.5 w-3.5 shrink-0"/>大乐透</button>
                    <button type="button" onClick={onOpenTournament} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs font-semibold text-amber-700 transition-colors hover:bg-amber-100"><Trophy className="h-3.5 w-3.5 shrink-0"/>武道大会</button>
                    <button type="button" onClick={onOpenLife} onMouseEnter={onPreloadLife} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-1.5 text-xs font-semibold text-blue-700 shadow-2xs transition-all duration-150 hover:border-blue-300 hover:bg-blue-100 hover:shadow-xs active:scale-95"><CalendarDays className="h-3.5 w-3.5 shrink-0"/>生活日程</button>
                    <button
                        type="button"
                        onClick={onOpenWorks}
                        onMouseEnter={onPreloadWorks}
                        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs font-semibold text-amber-800 shadow-2xs transition-all duration-150 hover:border-amber-300 hover:bg-amber-100 hover:text-amber-900 hover:shadow-xs active:scale-95"
                    >
                        <BookOpenText className="h-3.5 w-3.5 shrink-0 text-amber-600"/>世界作品
                    </button>
                    <button
                        type="button"
                        onClick={onOpenBounty}
                        onMouseEnter={onPreloadBounty}
                        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-fuchsia-200 bg-fuchsia-50 px-2.5 py-1.5 text-xs font-semibold text-fuchsia-700 shadow-2xs transition-all duration-150 hover:border-fuchsia-300 hover:bg-fuchsia-100 hover:shadow-xs active:scale-95"
                    >
                        <ClipboardList className="h-3.5 w-3.5 shrink-0"/>悬赏看板
                    </button>
                    <button
                        type="button"
                        onClick={onOpenCatalog}
                        onMouseEnter={onPreloadCatalog}
                        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 shadow-2xs transition-all duration-150 hover:border-orange-300 hover:bg-orange-50 hover:text-orange-600 hover:shadow-xs active:scale-95"
                    >
                        <BookOpenText className="h-3.5 w-3.5 shrink-0"/>世界图鉴
                    </button>
                    <button type="button" onClick={onOpenUsage} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-orange-200 bg-orange-50 px-2.5 py-1.5 text-xs font-semibold text-orange-700 hover:bg-orange-100"><BarChart3 className="h-3.5 w-3.5 shrink-0"/>用量统计</button>
                    <button
                        type="button"
                        onClick={onOpenWorldManagement}
                        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-slate-200/90 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 shadow-2xs transition-all duration-150 hover:border-orange-300 hover:bg-orange-50/50 hover:text-orange-600 hover:shadow-xs active:scale-95"
                    >
                        <Settings className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                        <span>世界管理</span>
                    </button>
                    <button
                        type="button"
                        onClick={onBackHome}
                        className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-slate-200/90 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 shadow-2xs transition-all duration-150 hover:border-orange-300 hover:bg-orange-50/50 hover:text-orange-600 hover:shadow-xs active:scale-95"
                    >
                        <ArrowLeft className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                        <span>返回文集</span>
                    </button>
                </div>

                {canScrollRight && (
                    <div className="pointer-events-none absolute inset-y-0 right-0 z-10 flex items-center bg-gradient-to-l from-slate-50 via-slate-50/90 to-transparent pl-5">
                        <button
                            type="button"
                            onClick={() => scrollByStep(1)}
                            aria-label="向右滚动菜单"
                            className="pointer-events-auto hidden sm:inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-slate-200 bg-white text-slate-500 shadow-xs transition-colors hover:border-orange-300 hover:bg-orange-50 hover:text-orange-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-300"
                        >
                            <ChevronRight className="h-3.5 w-3.5 shrink-0" />
                        </button>
                    </div>
                )}
            </div>
        </div>
    );
}

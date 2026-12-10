import {useState} from 'react';
import {Info} from 'lucide-react';
import WorldDialog from './WorldDialog';
import {decisionProcessGuides} from './decisionProcessGuides';
import type {DecisionGuideKind} from './decisionProcessGuides';
import {DecisionProcessSteps} from './DecisionProcessSteps';

export function DecisionProcessInfo({kind}: {kind: DecisionGuideKind}) {
    const [open, setOpen] = useState(false);
    // 领域配置还描述不经过模型的后台维护，避免把到期下架误认为居民决策。
    const guide = decisionProcessGuides[kind];
    const description = kind === 'exploration'
        ? `${guide.subtitle}；高等级装备与历史保留规则见执行边界。`
        : kind === 'market' ? `${guide.subtitle}；用途目标每日复核，承诺去重及未来装备受保护；后台补扫与失败返还限频。`
        : kind === 'main_schedule' ? `${guide.subtitle}；购票共享额度与发帖配额变化见流程和执行边界。`
        : kind === 'lottery' ? `${guide.subtitle}；购票额度由同一期的时段共享。`
        : kind === 'post_publish' ? `${guide.subtitle}；本机自动重排与历史配额修复见执行边界。`
        : guide.subtitle;
    return <>
        <button type="button" aria-label={`查看${guide.title}`} title={`${guide.title}：${guide.subtitle}`}
            aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-slate-400 transition-colors hover:bg-orange-50 hover:text-orange-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40">
            <Info className="h-4 w-4" aria-hidden="true"/>
        </button>
        {open && <WorldDialog title={guide.title} description={description} size="wide" onClose={() => setOpen(false)}>
            <DecisionProcessSteps guide={guide}/>
        </WorldDialog>}
    </>;
}

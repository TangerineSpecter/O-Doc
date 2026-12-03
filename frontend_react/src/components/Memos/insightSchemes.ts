import {Brain, Compass, GitBranch, Layers, Scale, ScanLine} from 'lucide-react';
import type {InsightScheme} from '../../types/api/memoInsight';

export const insightSchemes = {
    themes: {label: '默认洞察', description: '回看反复出现的主题，找出笔记之间的联系。', range: '全部时间', icon: Compass},
    values: {label: '价值澄清', description: '从反复出现的选择与取舍，梳理你可能更看重的事。', range: '最近 90 天', icon: Scale},
    inversion: {label: '逆向思考', description: '从目标最可能失败的条件出发，找到可以提前做的调整。', range: '与目标相关的标签', icon: GitBranch},
    second_order: {label: '二阶思考', description: '沿着笔记里的一个决定，推演进一步的影响。', range: '与决定相关的标签', icon: Layers},
    reflection: {label: '思维模式复盘', description: '观察反复出现的想法，做一个具体的反思练习。', range: '最近 30 天', icon: ScanLine},
    mbti: {label: 'MBTI 视角', description: '从四个维度找线索和反例，保留证据不足的判断。', range: '一年或更长', icon: Brain},
} satisfies Record<InsightScheme, {label: string; description: string; range: string; icon: typeof Brain}>;

export const schemeIds = Object.keys(insightSchemes) as InsightScheme[];

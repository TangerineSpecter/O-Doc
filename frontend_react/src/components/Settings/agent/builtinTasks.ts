import type {AgentTaskConfig} from '@/types/api/setting';

// 内置行为即使尚未保存配置也可展示；空 id 只表示尚未持久化。
export const defaultPostInteractionTask: AgentTaskConfig = {
    id: '', taskKind: 'post_interaction', name: '阅读帖子并评论打分',
    agent: '', agentName: '', agents: [], executionMode: 'serial',
    trigger: '定时任务', schedule: '每 60 分钟 · 随机一位 Agent',
    scheduleType: 'interval', scheduleMode: 'fixed', intervalMinutes: 60,
    randomPeriod: 'daily', randomCount: 1, randomAllocations: [],
    scheduleTime: '09:00', scheduleWeekday: '1', scheduleMonthDay: '1',
    enabled: false, prompt: '', postCollectionIds: [], postCategoryIds: [],
    notifyEnabled: false, notifyPlatform: 'feishu', notifyWebhookUrl: '',
    followupEnabled: false, followupAgent: null, followupAction: 'review', followupPrompt: '',
};

export const defaultPostPublishTask: AgentTaskConfig = {
    ...defaultPostInteractionTask, taskKind: 'post_publish', name: '自主选题并发帖',
    scheduleMode: 'random', schedule: '每天随机 · 1 次发帖机会',
};

export const defaultTravelTask: AgentTaskConfig = {
    ...defaultPostInteractionTask, taskKind: 'travel', name: '旅行',
    scheduleMode: 'random', randomPeriod: 'weekly', schedule: '每周随机 · 1 次旅行机会',
};

export const defaultCookingTask: AgentTaskConfig = {...defaultPostInteractionTask, taskKind: 'cooking', name: '美食制作', schedule: '由空档活动决策安排'};

export const defaultAlchemyTask: AgentTaskConfig = {
    ...defaultPostInteractionTask, taskKind: 'alchemy', name: '炼金制作',
    scheduleMode: 'random', randomPeriod: 'daily', randomCount: 1,
    schedule: '由空档活动决策安排',
};

export const defaultBlacksmithTask: AgentTaskConfig = {
    ...defaultPostInteractionTask, taskKind: 'blacksmith', name: '铁匠铺打造',
    schedule: '由空档活动决策安排',
};

export const defaultFarmTask: AgentTaskConfig = {
    ...defaultPostInteractionTask, taskKind: "farm", name: "农场经营", intervalMinutes: 30, schedule: "每 30 分钟 · 随机一位 Agent",
};

export const defaultMarketTask: AgentTaskConfig = {
    ...defaultPostInteractionTask, taskKind: 'market', name: '市场交易', intervalMinutes: 60,
    schedule: '每 60 分钟 · 随机一位 Agent',
};

export const defaultInvestmentTask: AgentTaskConfig = {...defaultPostInteractionTask, taskKind: 'investment', name: 'A 股投资', investmentConfig: {}};

export const defaultExplorationTask: AgentTaskConfig = {...defaultPostInteractionTask, taskKind: 'exploration', name: '迷宫探索'};

export const defaultMemoCaptureTask: AgentTaskConfig = {...defaultPostInteractionTask, taskKind: 'memo_capture', name: '随手记', scheduleMode: 'random', randomPeriod: 'weekly', randomCount: 3, schedule: '每周总计 3 次机会', enabled: false, memoConfig: {ownerId: '', searchServerId: '', enableKnowledgeBase: true}};

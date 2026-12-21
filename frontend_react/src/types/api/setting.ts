import type {RunTokenMetrics, TokenMetrics} from './tokenUsage';
import type {SocialFeeling} from './social';
// --- 类型定义 ---
export type ModelType = 'chat' | 'image' | 'image_generation' | 'embedding' | 'rerank';

export type ThinkingMode = 'default' | 'enabled' | 'disabled';
export type ThinkingProtocol = 'auto' | 'thinking' | 'enable_thinking' | 'adaptive' | 'reasoning_effort' | 'unsupported';
export type ReasoningEffort = 'default' | 'none' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';
export interface ThinkingCapability {
    supported: boolean;
    protocol: ThinkingProtocol;
    manualProtocol: boolean;
    reason: string;
    enabledEffort: string;
    effortOptions?: Exclude<ReasoningEffort, 'default'>[];
}
export interface ModelInput {
    name: string;
    type: ModelType;
    thinkingMode: ThinkingMode;
    thinkingProtocol: ThinkingProtocol;
    reasoningEffort: ReasoningEffort;
}

export interface AIModel {
    id: string;
    name: string;
    displayName?: string;
    thinkingMode?: ThinkingMode;
    thinkingProtocol?: ThinkingProtocol;
    reasoningEffort?: ReasoningEffort;
    thinkingCapability?: ThinkingCapability;
    type: ModelType;
}

export interface AIModelConnectionResult {
    ok: boolean;
    modelId: string;
    modelName: string;
    modelType: ModelType;
    providerName: string;
    statusCode?: number;
    elapsedMs: number;
    detail?: string;
    simulated?: boolean;
}

export interface AIProvider {
    id: string;
    name: string;
    type: 'OpenAi' | 'Google AI' | 'Xiaomi' | 'Qwen' | 'Doubao' | 'DeepSeek' | 'Ollama' | 'SiliconFlow' | 'MiniMax' | 'Grsai' | 'NewAPI' | 'custom';
    baseUrl: string;
    apiKey: string;
    models: AIModel[];
}

export interface SystemAIConfig {
    defaultChatModelId: string;
    simpleChatModelId: string;
    defaultImageModelId: string;
    defaultImageGenerationModelId: string;
    defaultEmbeddingModelId: string;
    defaultRerankModelId: string;
}

export interface ImageUploadConfig {
    maxLongEdge: number;
    maxFileSizeMb: number;
}

export interface AgentConfig {
    battleAppearance?: AgentBattleAppearance | null;
    archived?: boolean;
    archivedAt?: string | null;
    postCollectionIds?: string[];
    postCategoryIds?: string[];
    stamina?: string;
    profession?: string | null;
    professionName?: string;
    id: string;
    name: string;
    avatar: string;
    fullBodyImage?: string;
    model: string | null;
    modelDetail?: AIModel | null;
    roleProfile?: Partial<import('./agentPrompt').RoleProfile>;
    prompt: string;
    money: string;
    mcpServers: string[];
    skills: string[];
    feishuImEnabled: boolean;
    feishuAppId: string;
    feishuAppSecret: string;
    feishuVerificationToken: string;
    feishuEncryptKey: string;
    createdAt?: string;
    updatedAt?: string;
}

export interface AgentBattleAppearance {
    version: 1 | 2 | 3;
    sourceAssetId: string;
    cutoutAssetId: string;
    headAssetId?: string;
    characterAssetId?: string;
    sourceImageUrl: string;
    cutoutImageUrl: string;
    headImageUrl?: string;
    characterImageUrl?: string;
    transform: {x: number; y: number; scale: number; crop?: {x: number; y: number; width: number; height: number}; neckAnchor?: {x: number; y: number}; hairLayer?: 'front' | 'behind'};
    overlays?: BattleAppearanceOverlays;
}

export interface BattleOverlayTransform {x:number;y:number;scale:number;rotation:number}
export interface BattleAppearanceOverlays {leftHand:BattleOverlayTransform;rightHand:BattleOverlayTransform;weapon:BattleOverlayTransform}

export interface BattleAppearanceGenerationOptions {
    supportsTransparentBackground?: boolean;
    configured: boolean;
    message?: string;
    modelId?: string;
    modelName?: string;
    provider?: string;
    mode?: string;
    supportsReferenceImages?: boolean;
    maxReferenceImages?: number;
    agentReferenceImages?: {avatar?: string; fullBody?: string};
    aspectRatioOptions?: {value: string; label: string}[];
    imageSizeOptions?: {value: string; label: string}[];
    imageSizeOptionsByAspectRatio?: Record<string, {value: string; label: string}[]>;
    defaultAspectRatio?: string;
    defaultImageSize?: string;
    description?: string;
}

export interface BattleAppearanceImageTask {
    taskId: string;
    requestId: string;
    status: string;
    assetId?: string;
    imageUrl?: string;
    message?: string;
    retryAfterSeconds?: number;
    createdAt?: string;
    updatedAt?: string;
    elapsedSeconds?: number;
    waitLimitSeconds?: number;
}

export type SaveAgentConfigParams = Omit<AgentConfig, 'id' | 'archived' | 'archivedAt' | 'modelDetail' | 'money' | 'stamina' | 'createdAt' | 'updatedAt'> & {
    id?: string;
};

export type AgentMemoryType = 'preference' | 'fact' | 'project' | 'instruction' | 'other';
export type AgentMemoryStatus = 'active' | 'archived';

export interface AgentLongTermMemoryConfig {
    id: string;
    agent: string;
    scope: string;
    chatId: string;
    senderId: string;
    memoryType: AgentMemoryType;
    title: string;
    content: string;
    confidence: number;
    sourceCount: number;
    isPinned: boolean;
    status: AgentMemoryStatus;
    lastRecalledAt?: string | null;
    metadata?: Record<string, unknown>;
    createdAt?: string;
    updatedAt?: string;
}

export type SaveAgentLongTermMemoryParams = Pick<AgentLongTermMemoryConfig, 'memoryType' | 'title' | 'content' | 'status'> & {
    id?: string;
    isPinned?: boolean;
    scope?: string;
    chatId?: string;
    senderId?: string;
    confidence?: number;
};

export type AgentTaskScheduleType = 'daily' | 'weekly' | 'monthly' | 'interval';
export type AgentTaskRandomPeriod = 'daily' | 'weekly' | 'monthly' | 'yearly';
export type AgentTaskMcpToolScope = Record<string, string[]> | null;
export interface AgentTaskRandomProgress {
    captureCounts?: {recorded: number; skipped: number} | null;
    periodStart: string;
    periodEnd: string;
    mode: AgentTaskExecutionMode;
    targetCount: number;
    nextExecutionAt: string | null;
    status: 'scheduled' | 'running' | 'retrying' | 'complete';
    configPending: boolean;
    agents: {agentId: string; agentName: string; target: number; successCount: number; unavailable?: boolean}[];
}
export type AgentTaskNotifyPlatform = 'feishu';
export type AgentTaskExecutionMode = 'parallel' | 'serial';
export type AgentTaskFollowupAction = 'review' | 'continue_research';
export type AgentRunStatus = 'success' | 'failed' | 'running';
export type AgentRunStepStatus = AgentRunStatus | 'info';

export interface AgentTaskConfig {
    mcpToolScope?: AgentTaskMcpToolScope;
    marketConfig?: import('./decision').MarketDecisionConfig;
    memoConfig?: {ownerId?: string; searchServerId?: string; enableKnowledgeBase?: boolean};
    model?: string | null;
    investmentConfig?: import('./investment').InvestmentConfig;
    taskKind?: 'custom' | 'post_interaction' | 'post_publish' | 'travel' | 'farm' | 'market' | 'investment' | 'cooking' | 'alchemy' | 'blacksmith' | 'lottery' | 'fishing' | 'exploration' | 'memo_capture';
    blacksmithConfig?: {ownerId: string};
    publishConfig?: import('./agentPublish').AgentPublishConfig;
    fishingConfig?: {ownerId: string};
    lotteryConfig?: {ownerId: string};
    explorationConfig?: {ownerId: string};
    travelConfig?: import('./travel').TravelConfig;
    postCollectionIds?: string[];
    postCategoryIds?: string[];
    worldProgress?: {targetCount: number | null; processedCount: number; missedCount: number; nextExecutionAt: string | null; configPending: boolean} | null;
    id: string;
    name: string;
    agent: string;
    agentName: string;
    agents?: string[];
    agentNames?: string[];
    executionMode: AgentTaskExecutionMode;
    trigger: string;
    schedule: string;
    scheduleType: AgentTaskScheduleType;
    scheduleMode?: 'fixed' | 'random';
    randomPeriod?: AgentTaskRandomPeriod;
    randomCount?: number;
    randomAllocations?: {agentId: string; count: number}[];
    randomProgress?: AgentTaskRandomProgress | null;
    scheduleTime: string;
    scheduleWeekday: string;
    scheduleMonthDay: string;
    intervalMinutes: number;
    enabled: boolean;
    prompt: string;
    notifyEnabled: boolean;
    notifyPlatform: AgentTaskNotifyPlatform;
    notifyWebhookUrl: string;
    followupEnabled: boolean;
    followupAgent: string | null;
    followupAction: AgentTaskFollowupAction;
    followupPrompt: string;
    createdAt?: string;
    updatedAt?: string;
}

export type SaveAgentTaskConfigParams = Omit<AgentTaskConfig, 'id' | 'agentName' | 'agentNames' | 'randomProgress' | 'worldProgress' | 'createdAt' | 'updatedAt'> & {
    id?: string;
};

export interface AgentRunRecordConfig {
    tokenUsage?: RunTokenMetrics;
    chainTokenUsage?: TokenMetrics | null;
    travelProgress?: {journeyId: string; status: string; phase: string; updatedAt: string; nextAt: string | null; attempts: number; authorized: boolean} | null;
    id: string;
    task?: string | null;
    taskName: string;
    agent?: string | null;
    agentName: string;
    agentRuns?: AgentRunAgentConfig[];
    randomContext?: {planId: string; periodStart: string; periodEnd: string; slot: number; leaseToken: string} | Record<string, never>;
    trigger: string;
    status: AgentRunStatus;
    startedAt: string;
    duration: string;
    summary: string;
    output?: string;
    steps?: AgentRunStepConfig[];
    parentRecord?: string | null;
    sourceAgent?: string | null;
    followupDepth?: number;
    createdAt?: string;
    updatedAt?: string;
}

export type AgentActivityType = 'work' | 'publication' | 'interaction';

export interface AgentActivityArtifact {
    kind: 'agentPost' | 'articleComment' | 'articleAnnotation';
    id: string;
    articleId: string;
    collId: string;
    title: string;
}

export interface AgentActivity {
    rating?: number | null;
    id: string;
    type: AgentActivityType;
    status: AgentRunStatus | 'deferred' | 'paused';
    agent: Pick<AgentConfig, 'id' | 'name' | 'avatar'>;
    title: string;
    summary: string;
    currentAction?: string;
    occurredAt: string;
    runRecordId?: string | null;
    outputPreview?: string;
    artifact?: AgentActivityArtifact | null;
}

export interface AgentWorldAgentStatus {
    id: string;
    name: string;
    avatar: string;
    status: 'running' | 'idle';
    currentAction: string;
    latestTitle: string;
    todayCount: number;
}

export interface AgentActivityListResult {
    items: AgentActivity[];
    nextCursor?: string | null;
    hasMore: boolean;
}

export interface AgentRelationNode {
    archived?: boolean;
    currentAction?: string;
    nextActivityAt?: string | null;
    departed?: boolean;
    kind?: 'agent' | 'user';
    inventoryCount?: number;
    professionName?: string;
    combatProfessionName?: string;
    combatLevel?: number;
    id: string;
    name: string;
    avatar: string;
    money: string;
    stamina?: string;
    cooking?: import('./cooking').CookingSkill;
    alchemy?: import('./cooking').CookingSkill;
    fishing?: import('./cooking').CookingSkill;
    planting?: import('./farm').PlantingSkill;
    creativity: number;
    postCount: number;
    ratedPostCount: number;
    activeDays: number;
    status: 'running' | 'idle';
}

export interface AgentRelationEdge {
    sourceId: string;
    targetId: string;
    tier: string;
    sourceScore: number | null;
    targetScore: number | null;
    sourceRelation?: SocialFeeling | null;
    targetRelation?: SocialFeeling | null;
    oneWay?: boolean;
    band?: string;
    sourceName: string;
    targetName: string;
}

export interface AgentRelationGraph {
    nodes: AgentRelationNode[];
    edges: AgentRelationEdge[];
}

export interface AgentWorldSummary {
    todayActivityCount: number;
    todayWorkCount: number;
    activeAgentCount: number;
    latest: AgentActivity[];
    agents: AgentWorldAgentStatus[];
}

export interface AgentRunStepConfig {
    time?: string;
    status?: AgentRunStepStatus;
    title?: string;
    detail?: string;
    kind?: 'exploration';
    explorationId?: string;
    result?: {report?: string; [key: string]: unknown};
}

export interface AgentRunAgentConfig {
    agent: string;
    agentName: string;
    agentAvatar?: string;
    modelName?: string;
    status: AgentRunStatus;
    summary: string;
    content?: string;
    duration?: string;
    steps?: AgentRunStepConfig[];
}

export type MCPTransport = 'stdio' | 'sse' | 'streamableHttp';
export type MCPSource = 'system' | 'external';

export interface MCPToolConfig {
    name: string;
    description?: string;
    enabled: boolean;
}

export interface MCPServerConfig {
    id: string;
    name: string;
    transport: MCPTransport;
    command: string;
    args: string[];
    url: string;
    headers: Record<string, string>;
    env: Record<string, string>;
    source: MCPSource;
    enabled: boolean;
    availableInChat: boolean;
    description: string;
    tools?: MCPToolConfig[];
    createdAt?: string;
    updatedAt?: string;
}

export interface SystemMCPConfig {
    enabled: boolean;
    apiKey: string;
    endpoint: string;
}

export type SaveMCPServerConfigParams = Omit<MCPServerConfig, 'id' | 'createdAt' | 'updatedAt'> & {
    id?: string;
};

export type SkillSource = 'skillhub' | 'local' | 'built_in';

export interface SkillConfig {
    id: string;
    name: string;
    description: string;
    version: string;
    source: SkillSource;
    skillKey: string;
    entry: string;
    prompt: string;
    enabled: boolean;
    availableInChat: boolean;
    isSystem: boolean;
    manifest: Record<string, unknown>;
    createdAt?: string;
    updatedAt?: string;
}

export type SaveSkillConfigParams = Omit<SkillConfig, 'id' | 'isSystem' | 'createdAt' | 'updatedAt'> & {
    id?: string;
};

export type MemosPushFrequency = 'daily' | 'everyTwoDays' | 'weekly' | 'monthly';

export interface MemosPushConfig {
    enabled: boolean;
    pushTime: string;
    frequency: MemosPushFrequency;
    weekday: string;
    monthDay: string;
}

export interface ArticleRagScheduleConfig {
    enabled: boolean;
    runTime: string;
    endTime: string;
}

export type SyncProtocol = 'webdav' | 'ftp' | 'sftp';

export interface WebDavConfig {
    enabled: boolean;
    autoSyncEnabled: boolean;
    protocol?: SyncProtocol;
    url: string;
    host?: string;
    port?: number | null;
    remotePath: string;
    username: string;
    password: string;
    interval: number;
    useTls?: boolean;
    passive?: boolean;
    privateKey?: string;
    passphrase?: string;
    hostKey?: string;
}

export interface WebDavSyncStatus {
    status: 'idle' | 'running' | 'success' | 'error' | string;
    trigger: string;
    runnerId: string;
    lastStartedAt: string;
    lastSuccessAt: string;
    lastPullAt: string;
    lastPushAt: string;
    lastError: string;
    lastSummary: string[];
    lastSyncedSnapshotId: string;
    lastBaseSnapshotId?: string;
    lastUploadedSnapshotId: string;
    lastPulledSnapshotId: string;
    updatedAt: string;
    lastSafetyBackup?: string;
    lastMergeSummary?: {created?: number; updated?: number; deleted?: number; conflicts?: number};
    cancelRequested?: boolean;
    syncProgress?: number;
    autoSyncConsecutiveFailures?: number;
    autoSyncNextRetryAt?: string;
    autoSyncPaused?: boolean;
    autoSyncPauseNoticeSent?: boolean;
    autoSyncMaxFailures?: number;
}

export interface SyncHistoryEntry {
    snapshotId: string;
    generatedAt: string;
    source: string;
    deviceId: string;
    appVersion: string;
    recordCount: number;
    mediaCount: number;
    mediaBytes: number;
    snapshotBytes?: number | null;
}

export interface RuntimeInfo {
    firstStartedAt: string;
    lastStartedAt: string;
    uptimeSeconds: number;
}

export interface CityBinding {
    geonameId: number;
    countryCode: string;
    geonameName: string;
    originalName: string;
    adminName: string;
}

export interface CityCandidate extends CityBinding {
    proof?: string;
    country: string;
    latitude: string;
    longitude: string;
}

export interface CityService {
    enabled: boolean;
    autoGps: boolean;
    username: string;
}

export interface GeoLocation {
    bindings: CityBinding[];
    photoCount: number;
    id: string;
    country: string;
    city: string;
    latitude: string;
    longitude: string;
    createdAt?: string;
    updatedAt?: string;
}

export interface SaveGeoLocationParams {
    id?: string;
    country: string;
    city: string;
    latitude: string;
    longitude: string;
}

export interface AgentMemoryCapacity { count: number; characters: number; limit: number; characterLimit: number }
export interface AgentMemorySummary {
    active: AgentMemoryCapacity;
    archived: AgentMemoryCapacity;
    protectedCount: number;
    state: { enabledAt: string; processedDay: string | null; status: string; detail: string; updatedAt: string } | null;
}
export interface AgentMemorySource {
    id: string; kind: string; at: string; day: string; facts: Record<string, unknown>;
}
export interface AgentWorldMemoryMeta {
    version: number; topic: string; importance: number; milestone: boolean;
    humanOverride?: boolean; sources: AgentMemorySource[]; lastSupportedAt: string;
}

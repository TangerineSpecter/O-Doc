# system_settings/models.py
from decimal import Decimal

from django.db import models
from django.utils import timezone

from utils.id_generator import (
    generate_provider_id,
    generate_model_id,
    generate_agent_id,
    generate_agent_conversation_id,
    generate_agent_im_message_id,
    generate_agent_im_session_id,
    generate_agent_long_term_memory_id,
    generate_agent_short_term_memory_id,
    generate_agent_task_id,
    generate_agent_run_id,
    generate_agent_activity_id,
    generate_agent_affinity_id,
    generate_agent_creativity_id,
    generate_mcp_server_id,
    generate_skill_id,
    generate_location_id,
)


class AIProvider(models.Model):
    """AI模型提供商配置"""
    PROVIDER_TYPES = [
        ('OpenAi', 'OpenAI'),
        ('Google AI', 'Google AI'),
        ('Xiaomi', '小米 (Xiaomi)'),
        ('Qwen', '通义千问 (Qwen)'),
        ('Doubao', '豆包 (Doubao)'),
        ('DeepSeek', 'DeepSeek'),
        ('Ollama', 'Ollama'),
        ('SiliconFlow', 'SiliconFlow (硅基流动)'),
        ('MiniMax', 'MiniMax'),
        ('Grsai', 'Grsai'),
        ('NewAPI', 'New API'),
        ('custom', '自定义 (Custom)'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_provider_id,
        verbose_name='提供商ID',
        db_comment='提供商ID'
    )

    name = models.CharField(max_length=50, verbose_name='提供商名称', db_comment='提供商名称')

    type = models.CharField(
        max_length=20,
        choices=PROVIDER_TYPES,
        verbose_name='提供商类型',
        db_comment='提供商类型'
    )

    base_url = models.CharField(
        max_length=255,
        verbose_name='API Base URL',
        db_comment='API Base URL'
    )

    api_key = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='API Key',
        db_comment='API Key'
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_ai_provider'
        db_table_comment = 'AI 提供商表'
        verbose_name = 'AI提供商'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.name


class AIModel(models.Model):
    """具体的AI模型"""
    MODEL_TYPES = [
        ('chat', '对话 (Chat)'),
        ('image', '图像识别 (Image Recognition)'),
        ('image_generation', '图像生成 (Image Generation)'),
        ('embedding', '向量化 (Embedding)'),
        ('rerank', '重排序 (Rerank)'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_model_id,
        verbose_name='模型ID',
        db_comment='模型ID'
    )

    thinking_mode = models.CharField(max_length=16, default='default',
        choices=[('default', '默认'), ('enabled', '开启'), ('disabled', '关闭')])
    thinking_protocol = models.CharField(max_length=24, default='auto',
        choices=[('auto', '自动'), ('thinking', 'thinking.type'),
                 ('enable_thinking', 'enable_thinking'), ('adaptive', 'thinking.adaptive'),
                 ('reasoning_effort', 'reasoning_effort'),
                 ('unsupported', '不支持')])
    reasoning_effort = models.CharField(max_length=16, default='default',
        choices=[('default', '默认'), ('none', '关闭'), ('low', '低'), ('medium', '中'),
                 ('high', '高'), ('xhigh', '极高'), ('max', '最高')])

    # 级联删除：删除 Provider 时自动删除关联的 Models
    provider = models.ForeignKey(
        AIProvider,
        related_name='models',
        on_delete=models.CASCADE,
        verbose_name='所属提供商',
        db_comment='所属提供商ID'
    )

    name = models.CharField(max_length=100, verbose_name='模型实际名称 (Model ID)', db_comment='模型实际名称')

    display_name = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name='显示名称',
        db_comment='显示名称'
    )

    type = models.CharField(
        max_length=20,
        choices=MODEL_TYPES,
        verbose_name='模型类型',
        db_comment='模型类型'
    )

    class Meta:
        db_table = 'sys_ai_model'
        db_table_comment = 'AI 模型表'
        verbose_name = 'AI模型'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"{self.name} ({self.get_type_display()})"


class SystemSetting(models.Model):
    """通用系统设置存储 (Key-Value)"""
    key = models.CharField(max_length=50, primary_key=True, db_comment='设置键')
    value = models.JSONField(default=dict, db_comment='设置值')
    description = models.CharField(max_length=200, blank=True, db_comment='设置说明')

    class Meta:
        db_table = 'sys_setting'
        db_table_comment = '系统设置表'


class SyncEntityState(models.Model):
    """仅本机保存的同步修订与删除墓碑；其内容由 v2 快照清单携带。"""
    model_label = models.CharField(max_length=120)
    object_pk = models.CharField(max_length=255)
    content_hash = models.CharField(max_length=64, blank=True, default='')
    revision_at = models.DateTimeField(default=timezone.now)
    origin_device = models.CharField(max_length=80, blank=True, default='')
    is_deleted = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'sys_sync_entity_state'
        constraints = [
            models.UniqueConstraint(fields=['model_label', 'object_pk'], name='sync_entity_state_unique'),
        ]
        indexes = [models.Index(fields=['model_label', 'is_deleted'], name='sys_sync_en_model_l_0e6021_idx')]


class Agent(models.Model):
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)
    execution_resumed_at = models.DateTimeField(null=True, blank=True)
    post_collection_ids = models.JSONField(default=list, blank=True)
    post_category_ids = models.JSONField(default=list, blank=True)
    profession = models.ForeignKey("system_settings.WorldProfession", null=True, blank=True, on_delete=models.SET_NULL)
    """可配置的 AI Agent"""

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_id,
        verbose_name='Agent ID',
        db_comment='Agent ID'
    )

    name = models.CharField(max_length=50, verbose_name='Agent 名称', db_comment='Agent 名称')

    avatar = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='头像',
        db_comment='头像，可存储 URL、Emoji 或静态资源路径'
    )

    full_body_image = models.CharField(
        max_length=255, blank=True, default='',
        verbose_name='全身形象参考图',
        db_comment='角色全身立绘或设定拆解图的资源地址，随 Agent 配置同步'
    )

    loadout_portrait = models.CharField(
        max_length=255, blank=True, default='', verbose_name='冒险立绘',
        db_comment='装备页专属角色立绘资源地址，随 Agent 配置和 Asset 同步'
    )

    loadout_portrait_scale = models.FloatField(
        default=1.0, verbose_name='冒险立绘显示比例',
        db_comment='装备页立绘缩放，随 Agent 配置同步'
    )

    loadout_portrait_offset_x = models.FloatField(
        default=0.0, verbose_name='冒险立绘水平偏移',
        db_comment='装备页立绘水平位置，随 Agent 配置同步'
    )

    loadout_portrait_offset_y = models.FloatField(
        default=0.0, verbose_name='冒险立绘垂直偏移',
        db_comment='装备页立绘垂直位置，随 Agent 配置同步'
    )

    battle_appearance = models.JSONField(
        null=True, blank=True, default=None,
        verbose_name='战斗形象',
        db_comment='Agent 战斗头部素材与编辑参数，图片资源通过 Asset 同步'
    )

    model = models.ForeignKey(
        AIModel,
        related_name='agents',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name='使用模型',
        db_comment='使用模型ID'
    )

    role_profile = models.JSONField(default=dict, blank=True, verbose_name='角色设定', db_comment='结构化角色设定，随 Agent 同步')
    prompt = models.TextField(blank=True, default='', verbose_name='提示词', db_comment='提示词')

    money = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('10000.00'),
        verbose_name='金钱',
        db_comment='Agent 金钱余额，精确到分'
    )

    mcp_servers = models.JSONField(
        default=list,
        blank=True,
        verbose_name='MCP 配置',
        db_comment='MCP 服务配置列表'
    )

    skills = models.JSONField(
        default=list,
        blank=True,
        verbose_name='技能配置',
        db_comment='Skill 配置列表'
    )

    feishu_im_enabled = models.BooleanField(
        default=False,
        verbose_name='启用飞书 IM',
        db_comment='是否启用飞书 IM 消息通道'
    )

    feishu_app_id = models.CharField(
        max_length=80,
        blank=True,
        default='',
        verbose_name='飞书 App ID',
        db_comment='飞书开放平台应用 App ID'
    )

    feishu_app_secret = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='飞书 App Secret',
        db_comment='飞书开放平台应用 App Secret'
    )

    feishu_verification_token = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='飞书 Verification Token',
        db_comment='飞书事件订阅 Verification Token'
    )

    feishu_encrypt_key = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='飞书 Encrypt Key',
        db_comment='飞书事件订阅 Encrypt Key'
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent'
        constraints = [models.UniqueConstraint(fields=['name'], name='agent_name_unique')]
        db_table_comment = 'Agent 配置表'
        verbose_name = 'Agent'
        verbose_name_plural = verbose_name
        ordering = ['-updated_at']

    def __str__(self):
        return self.name

    @property
    def archived(self):
        return self.archived_at is not None

    def save(self, *args, **kwargs):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError('Agent 名称不能为空')
        return super().save(*args, **kwargs)


class AgentIMMessage(models.Model):
    """Agent IM 通道消息处理记录，用于事件幂等和排障"""

    PLATFORM_FEISHU = 'feishu'
    STATUS_RECEIVED = 'received'
    STATUS_REPLIED = 'replied'
    STATUS_FAILED = 'failed'
    STATUS_DUPLICATE = 'duplicate'

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_im_message_id,
        verbose_name='IM 消息记录 ID',
        db_comment='IM 消息记录 ID'
    )

    agent = models.ForeignKey(
        Agent,
        related_name='im_messages',
        on_delete=models.CASCADE,
        verbose_name='Agent',
        db_comment='Agent ID'
    )

    platform = models.CharField(max_length=20, default=PLATFORM_FEISHU, verbose_name='平台', db_comment='IM 平台')
    event_id = models.CharField(max_length=100, blank=True, default='', verbose_name='事件 ID', db_comment='平台事件 ID')
    message_id = models.CharField(max_length=120, verbose_name='消息 ID', db_comment='平台消息 ID')
    chat_id = models.CharField(max_length=120, blank=True, default='', verbose_name='会话 ID', db_comment='平台会话 ID')
    sender_id = models.CharField(max_length=120, blank=True, default='', verbose_name='发送者 ID', db_comment='平台发送者 ID')
    conversation_id = models.CharField(max_length=40, blank=True, default='', verbose_name='对话线程 ID', db_comment='Agent IM 对话线程 ID')
    message_type = models.CharField(max_length=40, blank=True, default='', verbose_name='消息类型', db_comment='平台消息类型')
    content = models.TextField(blank=True, default='', verbose_name='消息内容', db_comment='用户消息内容')
    response = models.TextField(blank=True, default='', verbose_name='Agent 回复', db_comment='Agent 回复内容')
    status = models.CharField(max_length=20, default=STATUS_RECEIVED, verbose_name='处理状态', db_comment='处理状态')
    error = models.TextField(blank=True, default='', verbose_name='错误信息', db_comment='处理失败错误信息')
    raw_event = models.JSONField(default=dict, blank=True, verbose_name='原始事件', db_comment='原始事件体')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent_im_message'
        db_table_comment = 'Agent IM 消息处理记录表'
        verbose_name = 'Agent IM 消息'
        verbose_name_plural = verbose_name
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['platform', 'message_id'],
                name='uniq_agent_im_platform_message',
            )
        ]


class AgentIMSession(models.Model):
    """Agent IM 会话摘要，用于长上下文压缩和恢复"""

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_im_session_id,
        verbose_name='IM 会话 ID',
        db_comment='IM 会话 ID'
    )

    agent = models.ForeignKey(
        Agent,
        related_name='im_sessions',
        on_delete=models.CASCADE,
        verbose_name='Agent',
        db_comment='Agent ID'
    )

    platform = models.CharField(max_length=20, default=AgentIMMessage.PLATFORM_FEISHU, verbose_name='平台', db_comment='IM 平台')
    chat_id = models.CharField(max_length=120, verbose_name='会话 ID', db_comment='平台会话 ID')
    sender_id = models.CharField(max_length=120, blank=True, default='', verbose_name='发送者 ID', db_comment='平台发送者 ID')
    conversation_id = models.CharField(
        max_length=40,
        default=generate_agent_conversation_id,
        verbose_name='当前对话线程 ID',
        db_comment='当前 Agent IM 对话线程 ID'
    )
    summary = models.TextField(blank=True, default='', verbose_name='会话摘要', db_comment='早期历史压缩摘要')
    summary_until = models.DateTimeField(blank=True, null=True, verbose_name='摘要截止时间', db_comment='已压缩摘要覆盖到的消息创建时间')
    summary_token_estimate = models.IntegerField(default=0, verbose_name='摘要 Token 估算', db_comment='摘要 Token 粗略估算')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent_im_session'
        db_table_comment = 'Agent IM 会话摘要表'
        verbose_name = 'Agent IM 会话'
        verbose_name_plural = verbose_name
        ordering = ['-updated_at']
        constraints = [
            models.UniqueConstraint(
                fields=['agent', 'platform', 'chat_id', 'sender_id'],
                name='uniq_agent_im_session_user',
            )
        ]


class AgentLongTermMemory(models.Model):
    """Agent 长期记忆，可由系统晋升或用户手动维护"""

    TYPE_PREFERENCE = 'preference'
    TYPE_FACT = 'fact'
    TYPE_PROJECT = 'project'
    TYPE_INSTRUCTION = 'instruction'
    TYPE_OTHER = 'other'
    MEMORY_TYPES = [
        (TYPE_PREFERENCE, '偏好'),
        (TYPE_FACT, '事实'),
        (TYPE_PROJECT, '项目'),
        (TYPE_INSTRUCTION, '指令'),
        (TYPE_OTHER, '其他'),
    ]

    STATUS_ACTIVE = 'active'
    STATUS_ARCHIVED = 'archived'
    STATUS_TYPES = [
        (STATUS_ACTIVE, '有效'),
        (STATUS_ARCHIVED, '已归档'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_long_term_memory_id,
        verbose_name='长期记忆 ID',
        db_comment='长期记忆 ID'
    )
    agent = models.ForeignKey(
        Agent,
        related_name='long_term_memories',
        on_delete=models.CASCADE,
        verbose_name='Agent',
        db_comment='Agent ID'
    )
    scope = models.CharField(max_length=20, default='user', verbose_name='记忆范围', db_comment='记忆范围')
    chat_id = models.CharField(max_length=120, blank=True, default='', verbose_name='会话 ID', db_comment='平台会话 ID')
    sender_id = models.CharField(max_length=120, blank=True, default='', verbose_name='发送者 ID', db_comment='平台发送者 ID')
    memory_type = models.CharField(max_length=20, choices=MEMORY_TYPES, default=TYPE_OTHER, verbose_name='记忆类型', db_comment='记忆类型')
    title = models.CharField(max_length=120, blank=True, default='', verbose_name='标题', db_comment='记忆标题')
    content = models.TextField(verbose_name='内容', db_comment='记忆内容')
    confidence = models.FloatField(default=0.8, verbose_name='置信度', db_comment='记忆置信度')
    is_pinned = models.BooleanField(default=False, verbose_name='固定记忆')
    source_count = models.PositiveIntegerField(default=1, verbose_name='来源次数', db_comment='来源次数')
    status = models.CharField(max_length=20, choices=STATUS_TYPES, default=STATUS_ACTIVE, verbose_name='状态', db_comment='状态')
    last_recalled_at = models.DateTimeField(blank=True, null=True, verbose_name='最后召回时间', db_comment='最后召回时间')
    metadata = models.JSONField(default=dict, blank=True, verbose_name='元数据', db_comment='元数据')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent_long_term_memory'
        db_table_comment = 'Agent 长期记忆表'
        verbose_name = 'Agent 长期记忆'
        verbose_name_plural = verbose_name
        ordering = ['-updated_at']
        indexes = [
            models.Index(fields=['agent', 'sender_id', 'status'], name='idx_agent_ltm_user_status'),
            models.Index(fields=['agent', 'chat_id', 'status'], name='idx_agent_ltm_chat_status'),
        ]


class AgentShortTermMemory(models.Model):
    """Agent 短期向量记忆元数据，向量内容存储在 ChromaDB"""

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_short_term_memory_id,
        verbose_name='短期记忆 ID',
        db_comment='短期记忆 ID'
    )
    agent = models.ForeignKey(
        Agent,
        related_name='short_term_memories',
        on_delete=models.CASCADE,
        verbose_name='Agent',
        db_comment='Agent ID'
    )
    chat_id = models.CharField(max_length=120, blank=True, default='', verbose_name='会话 ID', db_comment='平台会话 ID')
    sender_id = models.CharField(max_length=120, blank=True, default='', verbose_name='发送者 ID', db_comment='平台发送者 ID')
    conversation_id = models.CharField(max_length=40, blank=True, default='', verbose_name='对话线程 ID', db_comment='Agent IM 对话线程 ID')
    source_message = models.ForeignKey(
        AgentIMMessage,
        related_name='short_term_memories',
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        verbose_name='来源消息',
        db_comment='来源 IM 消息 ID'
    )
    content = models.TextField(verbose_name='内容', db_comment='短期记忆内容')
    expires_at = models.DateTimeField(verbose_name='过期时间', db_comment='过期时间')
    recall_count = models.PositiveIntegerField(default=0, verbose_name='召回次数', db_comment='召回次数')
    best_score = models.FloatField(default=0, verbose_name='最佳召回分数', db_comment='最佳召回分数')
    query_sources = models.JSONField(default=list, blank=True, verbose_name='查询来源', db_comment='查询来源列表')
    last_recalled_at = models.DateTimeField(blank=True, null=True, verbose_name='最后召回时间', db_comment='最后召回时间')
    promoted_at = models.DateTimeField(blank=True, null=True, verbose_name='晋升时间', db_comment='晋升为长期记忆时间')
    metadata = models.JSONField(default=dict, blank=True, verbose_name='元数据', db_comment='元数据')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent_short_term_memory'
        db_table_comment = 'Agent 短期记忆表'
        verbose_name = 'Agent 短期记忆'
        verbose_name_plural = verbose_name
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['agent', 'sender_id', 'expires_at'], name='idx_agent_stm_user_expire'),
            models.Index(fields=['agent', 'chat_id', 'expires_at'], name='idx_agent_stm_chat_expire'),
            models.Index(fields=['promoted_at', 'expires_at'], name='idx_agent_stm_promote_exp'),
        ]


class MCPServer(models.Model):
    """MCP 服务配置"""

    TRANSPORT_TYPES = [
        ('stdio', 'STDIO'),
        ('sse', 'SSE'),
        ('streamableHttp', 'Streamable HTTP'),
    ]

    SOURCE_TYPES = [
        ('system', '系统扫描'),
        ('external', '外部接入'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_mcp_server_id,
        verbose_name='MCP 服务ID',
        db_comment='MCP 服务ID'
    )

    name = models.CharField(max_length=80, unique=True, verbose_name='MCP 名称', db_comment='MCP 名称')
    transport = models.CharField(max_length=20, choices=TRANSPORT_TYPES, default='stdio', verbose_name='传输方式', db_comment='传输方式')
    command = models.CharField(max_length=255, blank=True, default='', verbose_name='启动命令', db_comment='启动命令')
    args = models.JSONField(default=list, blank=True, verbose_name='命令参数', db_comment='命令参数')
    url = models.CharField(max_length=255, blank=True, default='', verbose_name='服务 URL', db_comment='服务 URL')
    headers = models.JSONField(default=dict, blank=True, verbose_name='请求头', db_comment='请求头')
    env = models.JSONField(default=dict, blank=True, verbose_name='环境变量', db_comment='环境变量')
    source = models.CharField(max_length=20, choices=SOURCE_TYPES, default='external', verbose_name='来源', db_comment='来源')
    enabled = models.BooleanField(default=True, verbose_name='是否启用', db_comment='是否启用')
    available_in_chat = models.BooleanField(default=False, verbose_name='提供给 AI 对话', db_comment='是否可在 AI Chat 中装载')
    description = models.CharField(max_length=200, blank=True, default='', verbose_name='描述', db_comment='描述')
    tools = models.JSONField(default=list, blank=True, verbose_name='Tool 配置', db_comment='MCP Tool 配置列表')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_mcp_server'
        db_table_comment = 'MCP 服务配置表'
        verbose_name = 'MCP 服务'
        verbose_name_plural = verbose_name
        ordering = ['source', 'name']

    def __str__(self):
        return self.name


class Skill(models.Model):
    """SkillHub 或本地技能配置"""

    SOURCE_TYPES = [
        ('skillhub', 'SkillHub'),
        ('local', '本地导入'),
        ('built_in', '内置技能'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_skill_id,
        verbose_name='技能ID',
        db_comment='技能ID'
    )
    name = models.CharField(max_length=80, unique=True, verbose_name='技能名称', db_comment='技能名称')
    description = models.CharField(max_length=255, blank=True, default='', verbose_name='描述', db_comment='技能描述')
    version = models.CharField(max_length=40, blank=True, default='', verbose_name='版本', db_comment='技能版本')
    source = models.CharField(max_length=20, choices=SOURCE_TYPES, default='skillhub', verbose_name='来源', db_comment='技能来源')
    skill_key = models.CharField(max_length=80, blank=True, default='', verbose_name='技能键', db_comment='系统内置技能键')
    entry = models.CharField(max_length=255, blank=True, default='', verbose_name='入口', db_comment='SkillHub URL、本地包路径或 manifest 入口')
    prompt = models.TextField(blank=True, default='', verbose_name='提示词', db_comment='技能提示词')
    enabled = models.BooleanField(default=True, verbose_name='是否启用', db_comment='是否启用')
    available_in_chat = models.BooleanField(default=False, verbose_name='提供给 AI 对话', db_comment='是否可在 AI Chat 中装载')
    is_system = models.BooleanField(default=False, verbose_name='系统技能', db_comment='是否为系统内置技能')
    manifest = models.JSONField(default=dict, blank=True, verbose_name='Manifest', db_comment='技能 manifest')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_skill'
        db_table_comment = '技能配置表'
        verbose_name = '技能'
        verbose_name_plural = verbose_name
        ordering = ['source', 'name']

    def __str__(self):
        return self.name


class AgentTask(models.Model):
    """Agent 任务配置"""

    task_kind = models.CharField(max_length=40, choices=[('custom', '自定义任务'), ('post_interaction', '阅读帖子并评论打分'), ('post_publish', '自主选题并发帖'), ('travel', '旅行'), ('farm', '农场经营'), ('market', '市场交易'), ('investment', 'A 股投资'), ('cooking', '美食制作'), ('alchemy', '炼金制作'), ('blacksmith', '铁匠铺打造'), ('lottery', '大乐透购票'), ('fishing', '钓鱼'), ('exploration', '迷宫探索'), ('memo_capture', '随手记')], default='custom')
    memo_config = models.JSONField(default=dict, blank=True)
    cooking_config = models.JSONField(default=dict, blank=True)
    alchemy_config = models.JSONField(default=dict, blank=True)
    blacksmith_config = models.JSONField(default=dict, blank=True)
    fishing_config = models.JSONField(default=dict, blank=True)
    lottery_config = models.JSONField(default=dict, blank=True)
    farm_config = models.JSONField(default=dict, blank=True)
    market_config = models.JSONField(default=dict, blank=True)
    investment_config = models.JSONField(default=dict, blank=True)
    travel_config = models.JSONField(default=dict, blank=True)
    exploration_config = models.JSONField(default=dict, blank=True)
    mcp_tool_scope = models.JSONField(
        default=None,
        null=True,
        blank=True,
        verbose_name='任务 MCP 工具范围',
        db_comment='自定义任务允许装载的 MCP 工具；空值兼容 Agent 绑定工具，空对象表示不开放 MCP',
    )
    post_collection_ids = models.JSONField(default=list, blank=True)
    post_category_ids = models.JSONField(default=list, blank=True)
    world_state = models.JSONField(default=dict, blank=True)
    publish_config = models.JSONField(default=dict, blank=True)

    SCHEDULE_TYPES = [
        ('daily', '每天'),
        ('weekly', '每周'),
        ('monthly', '每月'),
        ('interval', '间隔'),
    ]

    NOTIFY_PLATFORMS = [
        ('feishu', '飞书机器人'),
    ]

    EXECUTION_MODES = [
        ('parallel', '并行执行'),
        ('serial', '串行执行'),
    ]

    FOLLOWUP_ACTIONS = [
        ('review', '评价作品'),
        ('continue_research', '继续调查'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_task_id,
        verbose_name='任务ID',
        db_comment='任务ID'
    )
    name = models.CharField(max_length=100, verbose_name='任务名称', db_comment='任务名称')
    agent = models.ForeignKey(
        Agent,
        related_name='tasks',
        on_delete=models.CASCADE,
        verbose_name='执行 Agent',
        db_comment='执行 Agent ID'
    )
    model = models.ForeignKey(AIModel, on_delete=models.SET_NULL, null=True, blank=True, related_name='agent_tasks', verbose_name='任务指定模型')
    agent_ids = models.JSONField(default=list, blank=True, verbose_name='执行 Agent 列表', db_comment='多 Agent 执行 ID 列表')
    execution_mode = models.CharField(max_length=20, choices=EXECUTION_MODES, default='parallel', verbose_name='执行模式', db_comment='多 Agent 执行模式')
    trigger = models.CharField(max_length=40, default='定时任务', verbose_name='触发方式', db_comment='触发方式')
    schedule = models.CharField(max_length=80, blank=True, default='', verbose_name='执行周期展示', db_comment='执行周期展示')
    schedule_type = models.CharField(max_length=20, choices=SCHEDULE_TYPES, default='daily', verbose_name='执行周期类型', db_comment='执行周期类型')
    schedule_mode = models.CharField(max_length=20, choices=[('fixed', '固定调度'), ('random', '周期随机')], default='fixed')
    random_period = models.CharField(max_length=20, choices=[('daily', '每天'), ('weekly', '每周'), ('monthly', '每月'), ('yearly', '每年')], default='daily')
    random_count = models.PositiveIntegerField(default=1)
    random_allocations = models.JSONField(default=dict, blank=True)
    random_cycle_snapshot = models.JSONField(default=dict, blank=True)
    schedule_time = models.CharField(max_length=10, blank=True, default='09:00', verbose_name='执行时间', db_comment='执行时间 HH:mm')
    schedule_weekday = models.CharField(max_length=2, blank=True, default='1', verbose_name='执行星期', db_comment='执行星期 0-6')
    schedule_month_day = models.CharField(max_length=2, blank=True, default='1', verbose_name='执行日期', db_comment='每月执行日期')
    interval_minutes = models.PositiveIntegerField(default=60, verbose_name='间隔分钟', db_comment='间隔执行分钟数')
    enabled = models.BooleanField(default=True, verbose_name='是否启用', db_comment='是否启用')
    prompt = models.TextField(blank=True, default='', verbose_name='任务提示词', db_comment='任务提示词')
    notify_enabled = models.BooleanField(default=False, verbose_name='是否通知', db_comment='任务完成后是否发送 Webhook 通知')
    notify_platform = models.CharField(max_length=20, choices=NOTIFY_PLATFORMS, default='feishu', verbose_name='通知平台', db_comment='Webhook 通知平台')
    notify_webhook_url = models.CharField(max_length=500, blank=True, default='', verbose_name='通知 Webhook', db_comment='Webhook 地址')
    followup_enabled = models.BooleanField(default=False, verbose_name='启用后续任务', db_comment='主任务完成后是否触发后续 Agent')
    followup_agent = models.ForeignKey(
        Agent,
        related_name='followup_tasks',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name='后续 Agent',
        db_comment='后续执行 Agent ID',
    )
    followup_action = models.CharField(
        max_length=30,
        choices=FOLLOWUP_ACTIONS,
        default='review',
        verbose_name='后续动作',
        db_comment='后续动作类型',
    )
    followup_prompt = models.TextField(blank=True, default='', verbose_name='后续要求', db_comment='后续 Agent 补充提示词')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent_task'
        db_table_comment = 'Agent 任务配置表'
        verbose_name = 'Agent 任务'
        verbose_name_plural = verbose_name
        ordering = ['-updated_at']

    def __str__(self):
        return self.name


class AgentRandomRuntime(models.Model):
    """本机随机计划和执行租约，不进入 WebDAV 快照。"""

    task = models.OneToOneField(AgentTask, primary_key=True, on_delete=models.CASCADE, related_name='random_runtime')
    state = models.JSONField(default=dict)
    lease_token = models.CharField(max_length=40, blank=True, default='')
    lease_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'sys_agent_random_runtime'


class AgentExecutionLease(models.Model):
    """所有任务共享的本机 Agent 执行锁；不进入同步。"""
    agent = models.OneToOneField(Agent, primary_key=True, on_delete=models.CASCADE)
    token = models.CharField(max_length=40, blank=True, default='')
    until = models.DateTimeField(null=True, blank=True)


class WorldActionRuntime(models.Model):
    """本机自动执行开关和世界执行锁；导入配置不会启用另一设备。"""
    id = models.CharField(primary_key=True, max_length=40, default='world')
    enabled = models.BooleanField(default=False)
    token = models.CharField(max_length=40, blank=True, default='')
    until = models.DateTimeField(null=True, blank=True)


class WorldAction(models.Model):
    """稳定机会及体力消费事实；体力通过成功记录按现实时间重放。"""
    id = models.CharField(primary_key=True, max_length=64)
    task = models.ForeignKey(AgentTask, null=True, on_delete=models.SET_NULL)
    agent = models.ForeignKey(Agent, null=True, on_delete=models.SET_NULL)
    actor_id = models.CharField(max_length=40, blank=True)
    record = models.OneToOneField('AgentRunRecord', null=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=20, default='claimed')
    result = models.JSONField(default=dict, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)
    energy_cost = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    consumed_at = models.DateTimeField(null=True)
    effects_done = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['actor_id', 'consumed_at'], name='world_action_actor_time'),
            models.Index(fields=['status', 'effects_done'], name='world_action_status_done'),
            models.Index(fields=['status', 'updated_at'], name='world_action_status_upd'),
        ]


class AgentRunRecord(models.Model):
    """Agent 任务执行记录"""

    STATUS_TYPES = [
        ('success', '成功'),
        ('failed', '失败'),
        ('running', '执行中'),
    ]

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_agent_run_id,
        verbose_name='执行记录ID',
        db_comment='执行记录ID'
    )
    task = models.ForeignKey(
        AgentTask,
        related_name='run_records',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name='任务',
        db_comment='任务ID'
    )
    task_name = models.CharField(max_length=100, verbose_name='任务名称', db_comment='任务名称快照')
    agent = models.ForeignKey(
        Agent,
        related_name='run_records',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name='执行 Agent',
        db_comment='执行 Agent ID'
    )
    agent_name = models.CharField(max_length=50, blank=True, default='', verbose_name='Agent 名称', db_comment='Agent 名称快照')
    agent_runs = models.JSONField(default=list, blank=True, verbose_name='Agent 执行明细', db_comment='多 Agent 执行明细')
    random_context = models.JSONField(default=dict, blank=True)
    trigger = models.CharField(max_length=40, default='定时任务', verbose_name='触发方式', db_comment='触发方式')
    status = models.CharField(max_length=20, choices=STATUS_TYPES, default='running', verbose_name='状态', db_comment='执行状态')
    duration = models.CharField(max_length=40, blank=True, default='', verbose_name='耗时', db_comment='耗时展示')
    summary = models.CharField(max_length=255, blank=True, default='', verbose_name='摘要', db_comment='执行摘要')
    output = models.TextField(blank=True, default='', verbose_name='输出内容', db_comment='Agent 生成的完整输出内容')
    steps = models.JSONField(default=list, blank=True, verbose_name='执行步骤', db_comment='执行步骤')
    parent_record = models.ForeignKey(
        'self',
        related_name='followup_records',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name='来源执行记录',
        db_comment='触发本次后续执行的记录 ID',
    )
    source_agent = models.ForeignKey(
        Agent,
        related_name='triggered_followup_records',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name='来源 Agent',
        db_comment='触发后续执行的来源 Agent ID',
    )
    followup_depth = models.PositiveSmallIntegerField(default=0, verbose_name='后续深度', db_comment='普通任务为 0，首层后续任务为 1')
    started_at = models.DateTimeField(default=timezone.now, verbose_name='开始时间', db_comment='开始时间')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_agent_run_record'
        db_table_comment = 'Agent 任务执行记录表'
        verbose_name = 'Agent 执行记录'
        verbose_name_plural = verbose_name
        ordering = ['-started_at', '-created_at']
        indexes = [
            models.Index(fields=['agent', 'started_at'], name='agent_run_agent_started'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['parent_record', 'source_agent', 'agent', 'followup_depth'],
                condition=models.Q(
                    followup_depth=1,
                    parent_record__isnull=False,
                    source_agent__isnull=False,
                    agent__isnull=False,
                ),
                name='uniq_agent_followup_run_src',
            ),
        ]

    def __str__(self):
        return f"{self.task_name} - {self.status}"


class AgentActivity(models.Model):
    """面向用户的 Agent 精选动态。"""

    TYPE_CHOICES = [
        ('work', '工作'),
        ('publication', '作品'),
        ('interaction', '互动'),
    ]
    STATUS_CHOICES = AgentRunRecord.STATUS_TYPES

    id = models.CharField(max_length=40, primary_key=True, default=generate_agent_activity_id)
    event_key = models.CharField(max_length=180, unique=True, verbose_name='事件唯一键', db_comment='用于幂等写入动态')
    activity_type = models.CharField(max_length=20, choices=TYPE_CHOICES, verbose_name='动态类型', db_comment='动态类型')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='success', verbose_name='状态', db_comment='动态状态')
    agent = models.ForeignKey(Agent, related_name='activities', on_delete=models.SET_NULL, blank=True, null=True)
    run_record = models.ForeignKey(AgentRunRecord, related_name='activities', on_delete=models.SET_NULL, blank=True, null=True)
    title = models.CharField(max_length=180, verbose_name='标题', db_comment='用户可读标题')
    summary = models.TextField(blank=True, default='', verbose_name='摘要', db_comment='用户可读摘要')
    current_action = models.CharField(max_length=180, blank=True, default='', verbose_name='当前动作', db_comment='精选执行动作')
    artifact_kind = models.CharField(max_length=30, blank=True, default='', verbose_name='作品类型', db_comment='关联作品类型')
    artifact_id = models.CharField(max_length=80, blank=True, default='', verbose_name='作品 ID', db_comment='文章、评论或批注 ID')
    artifact_article_id = models.CharField(max_length=80, blank=True, default='', verbose_name='文章 ID', db_comment='关联文章 ID')
    artifact_coll_id = models.CharField(max_length=80, blank=True, default='', verbose_name='文集 ID', db_comment='关联文集 ID')
    artifact_title = models.CharField(max_length=255, blank=True, default='', verbose_name='作品标题', db_comment='关联文章标题快照')
    action = models.CharField(max_length=20, blank=True, default='', verbose_name='动作', db_comment='publish、comment、rate、annotate、annotate_reply')
    stance = models.CharField(max_length=20, blank=True, default='', verbose_name='立场', db_comment='approve、neutral、disapprove')
    counterpart_type = models.CharField(max_length=20, blank=True, default='', verbose_name='对方类型', db_comment='agent 或 user')
    counterpart_id = models.CharField(max_length=80, blank=True, default='', verbose_name='对方标识', db_comment='对方 Agent 或用户标识快照')
    counterpart_name = models.CharField(max_length=120, blank=True, default='', verbose_name='对方名称', db_comment='对方名称快照')
    score_delta_basis = models.CharField(max_length=20, blank=True, default='', verbose_name='计分依据', db_comment='评论立场或评分原值')
    metadata = models.JSONField(default=dict, blank=True, verbose_name='展示元数据', db_comment='脱敏后的展示扩展信息')
    occurred_at = models.DateTimeField(default=timezone.now, verbose_name='发生时间', db_comment='动态发生时间')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'sys_agent_activity'
        db_table_comment = 'Agent 精选动态表'
        ordering = ['-occurred_at', '-created_at']
        indexes = [
            models.Index(fields=['activity_type', '-occurred_at'], name='idx_agent_act_type_time'),
            models.Index(fields=['agent', '-occurred_at'], name='idx_agent_act_agent_time'),
            models.Index(fields=['action', 'counterpart_id', '-occurred_at'], name='idx_agent_act_action_peer'),
        ]


class AgentAffinity(models.Model):
    """旧关系基线；三维关系迁移后由 SocialRelation 保存持续的有向感受。"""

    id = models.CharField(max_length=40, primary_key=True, default=generate_agent_affinity_id)
    actor = models.ForeignKey(Agent, related_name='affinities_out', on_delete=models.CASCADE)
    counterpart = models.ForeignKey(Agent, related_name='affinities_in', on_delete=models.CASCADE)
    score = models.SmallIntegerField(default=0, verbose_name='好感度', db_comment='-100至100；旧快照迁移基线')
    band = models.CharField(max_length=20, default='初识', verbose_name='单方等级', db_comment='只看这一方向分数的等级，用于滞后')
    tier = models.CharField(max_length=20, default='初识', verbose_name='关系等级', db_comment='结合双方后的展示等级')
    event_count = models.PositiveIntegerField(default=0, verbose_name='窗口内事件数', db_comment='最近 30 天计入的互动数')
    computed_at = models.DateTimeField(default=timezone.now, verbose_name='计算时间', db_comment='最近一次重算时间')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'sys_agent_affinity'
        db_table_comment = 'Agent 好感度快照'
        constraints = [
            models.UniqueConstraint(fields=['actor', 'counterpart'], name='uniq_agent_affinity_pair'),
        ]
        indexes = [
            models.Index(fields=['counterpart', 'tier'], name='idx_agent_affinity_peer'),
        ]


class AgentCreativity(models.Model):
    """Agent 最近 30 天的创作力快照。"""

    id = models.CharField(max_length=40, primary_key=True, default=generate_agent_creativity_id)
    agent = models.OneToOneField(Agent, related_name='creativity', on_delete=models.CASCADE)
    score = models.PositiveSmallIntegerField(default=0, verbose_name='创作力', db_comment='0-100')
    post_count = models.PositiveIntegerField(default=0, verbose_name='发帖数', db_comment='窗口内发帖数')
    rated_post_count = models.PositiveIntegerField(default=0, verbose_name='获评帖数', db_comment='窗口内被他人评分的帖数')
    active_days = models.PositiveSmallIntegerField(default=0, verbose_name='活跃天数', db_comment='窗口内有发帖的天数')
    computed_at = models.DateTimeField(default=timezone.now, verbose_name='计算时间', db_comment='最近一次重算时间')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'sys_agent_creativity'
        db_table_comment = 'Agent 创作力快照'


class GeoLocation(models.Model):
    """图片拍摄地点配置"""

    id = models.CharField(
        max_length=40,
        primary_key=True,
        default=generate_location_id,
        verbose_name='地点ID',
        db_comment='地点ID'
    )

    country = models.CharField(max_length=100, verbose_name='国家', db_comment='国家')
    city = models.CharField(max_length=100, verbose_name='城市', db_comment='城市')
    latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        verbose_name='纬度',
        db_comment='纬度'
    )
    longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        verbose_name='经度',
        db_comment='经度'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间', db_comment='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间', db_comment='更新时间')

    class Meta:
        db_table = 'sys_geo_location'
        db_table_comment = '地理位置配置表'
        verbose_name = '地理位置'
        verbose_name_plural = verbose_name
        ordering = ['country', 'city']
        unique_together = ('country', 'city')

    def __str__(self):
        return f"{self.country} - {self.city}"

from .agent_world.models import (WorldCategory, WorldProfession, WorldProfessionCategory, WorldIncomeConfig, WorldLedger, WorldIncomeEvent, WorldChange, WorldCategoryMigration, WorldMonthSettlement)  # noqa: E402,F401
from .agent_world.travel_models import TravelDestination, TravelSeedState, TravelJourney, TravelNode, AgentInventoryItem, TravelRuntime, TravelMaterialCache  # noqa: E402,F401

from .agent_world.farm_models import FarmCatalog, AgentFarm, FarmOperation  # noqa: E402,F401

from .agent_world.market_models import MarketConfig, MarketBatch, MarketListing, MarketSession, MarketTransaction, MarketRuntime, MarketIntegrity  # noqa: E402,F401

from .agent_world.market_plan_models import MarketPlan, MarketGoal, MarketDisposition, MarketDispositionTask, MarketNoBuy, MarketTick  # noqa: E402,F401

from .agent_world.investment_models import InvestmentAccount, InvestmentDecision, InvestmentTrade, InvestmentNewsClaim, InvestmentIntegrity, InvestmentCache  # noqa: E402,F401

from .agent_world.bounty_models import Bounty, BountyInvite, BountyDelivery  # noqa: E402,F401

from .agent_world.life_models import LifeConfig, LifeProfile, LifeGoal, LifeCycle, LifeItem, LifeRevision  # noqa: E402,F401
from .agent_world.life_models import LifeIntegrity  # noqa: E402,F401

from .agent_world.social_models import (SocialConfig, Moment, MomentComment, MomentLike, SocialInbox, SocialRelation, SocialEvent, SocialOpportunity, SocialTheatreEvent, SocialIntegrity)  # noqa: E402,F401

from .agent_world.cooking_models import CookingCatalog, CookingSkill, CookingOperation, CookingIntegrity  # noqa: E402,F401
from .agent_world.alchemy_models import AlchemyCatalog, AlchemySkill, AlchemyOperation, AlchemyIntegrity  # noqa: E402,F401
from .agent_world.blacksmith_models import BlacksmithCatalog, BlacksmithOperation, BlacksmithIntegrity, BlacksmithGoal  # noqa: E402,F401

from .token_usage.models import AgentTokenUsage, AgentTokenUsageDaily  # noqa: E402,F401

from .agent_world.memory.models import AgentMemoryState, AgentMemoryLease  # noqa: E402,F401

from .agent_world.combat.models import (CombatCatalog, CombatConfig, CombatProfile, EquipmentInstance, Exploration, CombatEncounter, CombatFact, CombatIntegrity, CombatRuntime)  # noqa: E402,F401

from .agent_world.lottery_models import LotteryConfig, LotteryRound, LotteryTicket, LotteryIntegrity  # noqa: E402,F401

from .agent_world.fishing.models import FishingCatalog, FishingConfig, FishingProfile, FishingTrip, FishingEvent, FishingIntegrity, FishingRuntime  # noqa: E402,F401
from .agent_world.fishing.analytics_models import FishingTripCoverage, FishingTripDay  # noqa: E402,F401

from .agent_world.tournament_models import Tournament, TournamentRound, TournamentMatch, TournamentReward, TournamentRuntime, TournamentIntegrity, TournamentIllustration  # noqa: E402,F401

from .agent_world.life_models import LifeInterleavingState

from .agent_world.combat.party_models import AdventureParty, AdventureMember, AdventureWave, AdventureEvent  # noqa: E402,F401
from .agent_world.combat.analytics_models import CombatPartyCoverage, CombatPartyDay, CombatPartySettlement, CombatSoloSettlement  # noqa: E402,F401
from .agent_world.combat.reservation_models import AdventurePlanningDay, AdventureReservation  # noqa: E402,F401
from .agent_world.analytics.models import ResidentAnalyticsDay, ResidentAnalyticsWork  # noqa: E402,F401


class GeoBinding(models.Model):
    """每个 GeoNames 地点只指向一个本地城市，允许多个城区归入同一城市。"""
    geoname_id = models.PositiveBigIntegerField(primary_key=True)
    location = models.ForeignKey(GeoLocation, related_name='bindings', on_delete=models.CASCADE)
    country_code = models.CharField(max_length=2)
    geoname_name = models.CharField(max_length=200)
    original_name = models.CharField(max_length=300, blank=True)
    admin_name = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = 'sys_geo_binding'
        ordering = ['geoname_id']

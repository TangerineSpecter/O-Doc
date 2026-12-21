from django.db.models import Q
from urllib.parse import urlsplit
from decimal import Decimal
from django.db import transaction

from rest_framework import serializers
from .models import Agent, AgentActivity, AgentLongTermMemory, AgentRunRecord, AgentTask, AIProvider, AIModel, MCPServer, Skill, GeoLocation, GeoBinding
from .agent_world.scope_validation import PostScopeValidation
from .agent_world.farm_gate import guarded as farm_guarded

class AIModelSerializer(serializers.ModelSerializer):
    thinking_capability = serializers.SerializerMethodField()

    def get_thinking_capability(self, obj):
        from utils.thinking_capabilities import capability
        return capability({'provider_type': obj.provider.type, 'model_name': obj.name,
                           'model_type': obj.type, 'thinking_protocol': obj.thinking_protocol})

    class Meta:
        model = AIModel
        fields = ['id', 'name', 'type', 'provider', 'thinking_mode', 'thinking_protocol', 'reasoning_effort', 'thinking_capability']
        read_only_fields = ['id']
        # provider 字段在嵌套时可选，但在单独创建时必填
        extra_kwargs = {'provider': {'required': False}}

    def validate(self, attrs):
        from utils.thinking import thinking_body
        instance = self.instance
        mode = attrs.get('thinking_mode', getattr(instance, 'thinking_mode', 'default'))
        effort = attrs.get('reasoning_effort', getattr(instance, 'reasoning_effort', 'default'))
        protocol = attrs.get('thinking_protocol', getattr(instance, 'thinking_protocol', 'auto'))
        model_type = attrs.get('type', getattr(instance, 'type', 'chat'))
        provider = attrs.get('provider', getattr(instance, 'provider', None))
        if mode != 'default' and effort != 'default':
            raise serializers.ValidationError({'reasoning_effort': '思考模式和思考强度不能同时指定，请使用其中一种'})
        if mode != 'default' or effort != 'default':
            if model_type not in ('chat', 'image'):
                raise serializers.ValidationError({'thinking_mode': '此模型类型不支持思考控制'})
            try:
                thinking_body({'thinking_mode': mode, 'thinking_protocol': protocol, 'reasoning_effort': effort,
                               'provider_type': provider.type if provider else '',
                               'base_url': provider.base_url if provider else '', 'model_type': model_type,
                               'model_name': attrs.get('name', getattr(instance, 'name', ''))})
            except ValueError as exc:
                raise serializers.ValidationError({'reasoning_effort' if effort != 'default' else 'thinking_protocol': str(exc)}) from exc
        return attrs

class AIProviderSerializer(serializers.ModelSerializer):
    # 嵌套显示 models，read_only=True 表示更新 Provider 时不直接覆盖整个 models 列表，而是通过单独接口管理
    models = AIModelSerializer(many=True, read_only=True)

    class Meta:
        model = AIProvider
        fields = ['id', 'name', 'type', 'base_url', 'api_key', 'models']
        read_only_fields = ['id']

    def validate(self, attrs):
        provider_type = attrs.get('type', self.instance.type if self.instance else None)
        if provider_type != 'NewAPI':
            return attrs
        base_url = str(attrs.get('base_url', self.instance.base_url if self.instance else '') or '').strip().rstrip('/')
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or (parsed.path and not parsed.path.endswith('/v1'))):
            raise serializers.ValidationError({'baseUrl': 'New API 地址应填写实例地址或以 /v1 结尾的 API 地址'})
        attrs['base_url'] = base_url if parsed.path else f'{base_url}/v1'
        return attrs

class AgentSerializer(PostScopeValidation, serializers.ModelSerializer):
    archived = serializers.BooleanField(read_only=True)
    stamina = serializers.SerializerMethodField()
    profession_name = serializers.CharField(source="profession.name", read_only=True, default="")
    model_detail = AIModelSerializer(source='model', read_only=True)

    class Meta:
        model = Agent
        fields = [
            'id',
            'archived', 'archived_at',
            'name',
            'avatar',
            'full_body_image',
            'model',
            'model_detail',
            'prompt', 'role_profile',
            'money', 'profession', 'profession_name',
            'post_collection_ids', 'post_category_ids', 'stamina',
            'mcp_servers',
            'skills',
            'feishu_im_enabled',
            'feishu_app_id',
            'feishu_app_secret',
            'feishu_verification_token',
            'feishu_encrypt_key',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'archived_at', 'model_detail', 'money', 'created_at', 'updated_at']
        extra_kwargs = {'name': {'validators': []}}

    def validate_role_profile(self, value):
        from .agent_role import validate_profile
        try:
            validated = validate_profile(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return {**((self.instance.role_profile or {}) if self.instance else {}), **validated}

    def get_stamina(self, obj):
        stamina_map = self.context.get('stamina_map')
        if stamina_map is not None and obj.pk in stamina_map:
            return str(stamina_map[obj.pk].quantize(Decimal('0.01')))
        from .agent_world.execution import stamina
        return str(stamina(obj).quantize(Decimal('0.01')))

    @transaction.atomic
    def create(self, validated_data):
        return super().create(validated_data)

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Agent 名称不能为空")
        from .agent_archive import check_name
        check_name(value, self.instance.pk if self.instance else None)
        return value

    def validate_full_body_image(self, value):
        from assets.models import Asset
        from utils.resource_assets import extract_resource_id_from_view_url, get_resource_view_url

        value = value.strip()
        if not value:
            return ''
        resource_id = extract_resource_id_from_view_url(value)
        if not resource_id or value != get_resource_view_url(resource_id):
            raise serializers.ValidationError('请选择已上传的形象参考图')
        request = self.context.get('request')
        if request is None or not request.user.is_authenticated:
            raise serializers.ValidationError('请登录后配置形象参考图')
        from utils.drf_utils import get_current_user_identifier
        if not Asset.objects.filter(pk=resource_id, file_type='image', is_valid=True,
                                    uploader=get_current_user_identifier(request)).exists():
            raise serializers.ValidationError('形象参考图不存在或不属于当前用户')
        return value

    def validate_mcp_servers(self, value):
        if value in (None, ''):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("MCP 配置必须是数组")
        return value

    def validate_skills(self, value):
        if value in (None, ''):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("技能配置必须是数组")
        skill_ids = [item for item in value if isinstance(item, str) and item]
        if len(skill_ids) != len(value):
            raise serializers.ValidationError("技能配置必须是技能 ID 数组")
        existing_ids = set(Skill.objects.filter(id__in=skill_ids).values_list('id', flat=True))
        missing_ids = [skill_id for skill_id in skill_ids if skill_id not in existing_ids]
        if missing_ids:
            raise serializers.ValidationError(f"技能不存在：{', '.join(missing_ids)}")
        return value

    def validate(self, attrs):
        feishu_enabled = attrs.get(
            'feishu_im_enabled',
            getattr(self.instance, 'feishu_im_enabled', False)
        )
        if not feishu_enabled:
            return attrs

        required_fields = {
            'feishu_app_id': '请填写飞书 App ID',
            'feishu_app_secret': '请填写飞书 App Secret',
        }
        errors = {}
        for field, message in required_fields.items():
            value = attrs.get(field, getattr(self.instance, field, ''))
            if not str(value or '').strip():
                errors[field] = message
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class AgentLongTermMemorySerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentLongTermMemory
        fields = [
            'id',
            'agent',
            'scope',
            'chat_id',
            'sender_id',
            'memory_type',
            'title',
            'content',
            'confidence',
            'source_count',
            'is_pinned',
            'status',
            'last_recalled_at',
            'metadata',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'agent', 'source_count', 'last_recalled_at', 'metadata', 'created_at', 'updated_at']

    def validate(self, attrs):
        scope = attrs.get('scope', self.instance.scope if self.instance else 'agent')
        if scope not in ('agent', 'user', 'chat'):
            raise serializers.ValidationError({'scope': '记忆范围无效'})
        if self.instance is None or any(k in attrs for k in ('scope', 'sender_id', 'chat_id')):
            sender = attrs.get('sender_id', self.instance.sender_id if self.instance else '')
            chat = attrs.get('chat_id', self.instance.chat_id if self.instance else '')
            if scope == 'agent':
                attrs['sender_id'], attrs['chat_id'] = '', ''
            elif scope == 'user' and not sender and not (self.instance and scope == self.instance.scope and sender == self.instance.sender_id):
                raise serializers.ValidationError({'sender_id': '用户专属记忆需要发送者 ID'})
            elif scope == 'chat' and not chat:
                raise serializers.ValidationError({'chat_id': '会话专属记忆需要会话 ID'})
        return attrs

    def validate_memory_type(self, value):
        valid_types = {choice[0] for choice in AgentLongTermMemory.MEMORY_TYPES}
        if value not in valid_types:
            raise serializers.ValidationError("记忆类型无效")
        return value

    def validate_status(self, value):
        valid_statuses = {choice[0] for choice in AgentLongTermMemory.STATUS_TYPES}
        if value not in valid_statuses:
            raise serializers.ValidationError("记忆状态无效")
        return value

    def validate_title(self, value):
        return str(value or '').strip()

    def validate_content(self, value):
        value = str(value or '').strip()
        if not value:
            raise serializers.ValidationError("记忆内容不能为空")
        return value


class MCPServerSerializer(serializers.ModelSerializer):
    class Meta:
        model = MCPServer
        fields = [
            'id',
            'name',
            'transport',
            'command',
            'args',
            'url',
            'headers',
            'env',
            'source',
            'enabled',
            'available_in_chat',
            'description',
            'tools',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("MCP 名称不能为空")
        return value

    def validate_args(self, value):
        if value in (None, ''):
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split('\n') if item.strip()]
        if not isinstance(value, list):
            raise serializers.ValidationError("命令参数必须是数组")
        return value

    def validate_env(self, value):
        if value in (None, ''):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("环境变量必须是对象")
        return value

    def validate_headers(self, value):
        if value in (None, ''):
            return {}
        if isinstance(value, list):
            header_items = []
            for item in value:
                if not isinstance(item, dict) or item.get('enabled') is False:
                    continue
                header_items.append((item.get('key'), item.get('value')))
        elif isinstance(value, dict):
            header_items = value.items()
        else:
            raise serializers.ValidationError("请求头必须是对象")
        normalized = {}
        for key, header_value in header_items:
            header_key = self._normalize_header_key(key)
            if not header_key:
                continue
            normalized_value = str(header_value or '').strip()
            if header_key.lower() == 'authorization':
                if normalized_value.lower().startswith('bearer '):
                    normalized_value = f"Bearer {normalized_value[7:].strip()}"
                elif normalized_value.lower().startswith('tvly-'):
                    normalized_value = f"Bearer {normalized_value}"
            normalized[header_key] = normalized_value
        return normalized

    @staticmethod
    def _normalize_header_key(value):
        raw_key = str(value or '').strip()
        compact_key = raw_key.lower().lstrip('_').replace('_', '')
        if compact_key == 'authorization':
            return 'Authorization'
        if compact_key in ('content-type', 'contenttype'):
            return 'Content-Type'
        if compact_key in ('mcp-protocol-version', 'mcpprotocolversion'):
            return 'MCP-Protocol-Version'
        return raw_key.lstrip('_')

    def validate_tools(self, value):
        if value in (None, ''):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("Tool 配置必须是数组")
        normalized = []
        for item in value:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            if not name:
                continue
            normalized.append({
                'name': name,
                'description': str(item.get('description') or '').strip(),
                'enabled': bool(item.get('enabled', True)),
            })
        return normalized


class SkillSerializer(serializers.ModelSerializer):
    class Meta:
        model = Skill
        fields = [
            'id',
            'name',
            'description',
            'version',
            'source',
            'skill_key',
            'entry',
            'prompt',
            'enabled',
            'available_in_chat',
            'is_system',
            'manifest',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'is_system', 'created_at', 'updated_at']

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("技能名称不能为空")
        return value

    def validate_manifest(self, value):
        if value in (None, ''):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("Manifest 必须是对象")
        return value


class AgentRandomAllocationsField(serializers.Field):
    """以列表传输 Agent ID，避免驼峰转换器修改字典中的动态 ID 键。"""

    def to_representation(self, value):
        return [{'agent_id': agent_id, 'count': count} for agent_id, count in value.items()]

    def to_internal_value(self, data):
        if not isinstance(data, list):
            raise serializers.ValidationError('Agent 次数分配必须为列表')
        result = {}
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get('agent_id'), str) or not item['agent_id']:
                raise serializers.ValidationError('请提供有效的 Agent ID')
            if item['agent_id'] in result or type(item.get('count')) is not int or item['count'] < 0:
                raise serializers.ValidationError('Agent 不可重复，分配次数须为非负整数')
            result[item['agent_id']] = item['count']
        return result


class AgentTaskSerializer(PostScopeValidation, serializers.ModelSerializer):
    world_progress = serializers.SerializerMethodField()
    random_allocations = AgentRandomAllocationsField(required=False)
    random_count = serializers.IntegerField(min_value=1, max_value=10000, required=False)
    mcp_tool_scope = serializers.JSONField(required=False, allow_null=True)
    random_progress = serializers.SerializerMethodField()
    agent_name = serializers.CharField(source='agent.name', read_only=True)
    agents = serializers.ListField(
        child=serializers.CharField(),
        source='agent_ids',
        required=False,
        allow_empty=False,
    )
    agent_names = serializers.SerializerMethodField()

    class Meta:
        model = AgentTask
        fields = [
            'id',
            'name',
            'memo_config', 'cooking_config', 'alchemy_config', 'blacksmith_config', 'lottery_config', 'fishing_config', 'exploration_config', 'task_kind', 'publish_config', 'travel_config', 'farm_config', 'market_config', 'investment_config', 'post_collection_ids', 'post_category_ids', 'world_progress',
            'mcp_tool_scope',
            'agent',
            'agent_name',
            'agents',
            'agent_names',
            'model',
            'execution_mode',
            'trigger',
            'schedule',
            'schedule_type',
            'schedule_mode', 'random_period', 'random_count', 'random_allocations', 'random_progress',
            'schedule_time',
            'schedule_weekday',
            'schedule_month_day',
            'interval_minutes',
            'enabled',
            'prompt',
            'notify_enabled',
            'notify_platform',
            'notify_webhook_url',
            'followup_enabled',
            'followup_agent',
            'followup_action',
            'followup_prompt',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'agent_name', 'agent_names', 'created_at', 'updated_at']

    def get_agent_names(self, obj):
        ids = obj.agent_ids if isinstance(obj.agent_ids, list) else []
        if not ids and obj.agent_id:
            ids = [obj.agent_id]
        if not ids:
            return []
        # 列表序列化时复用同一份 Agent 名称缓存，避免每个任务各查一次。
        cache = self.context.setdefault('_agent_name_map', {})
        missing = [agent_id for agent_id in ids if agent_id not in cache]
        if missing:
            for agent in Agent.objects.filter(id__in=missing):
                cache[agent.id] = agent.name + ('（已归档）' if agent.archived else '')
        return [cache[agent_id] for agent_id in ids if agent_id in cache]

    def get_random_progress(self, obj):
        if obj.task_kind in ('post_interaction', 'post_publish', 'travel', 'farm', 'market', 'investment', 'cooking', 'blacksmith', 'exploration'):
            return None
        from .agent_random_schedule import progress
        return progress(obj)

    def get_world_progress(self, obj):
        if obj.task_kind not in ('post_interaction', 'post_publish', 'travel', 'farm', 'market', 'investment', 'cooking', 'blacksmith', 'exploration'):
            return None
        from .agent_world.action_schedule import progress
        return progress(obj)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.task_kind == 'memo_capture':
            from memos.models import MemoCaptureAuthorization
            data['enabled'] = MemoCaptureAuthorization.objects.filter(pk=instance.pk, enabled=True).exists()
        if instance.task_kind == 'market' and isinstance(data.get('market_config'), dict):
            from .agent_world.life_models import LifeConfig
            owner = (instance.market_config or {}).get('owner_id')
            settings = LifeConfig.objects.filter(pk=owner).values_list('settings', flat=True).first() if owner else None
            if isinstance(settings, dict):
                data['market_config'] = {**data['market_config'],
                                         'market_automation_v2': bool(settings.get('market_automation_v2', False))}
        return data

    @farm_guarded
    @transaction.atomic
    def create(self, validated_data):
        if validated_data.get('task_kind') == 'memo_capture':
            import hashlib
            owner = validated_data['memo_config']['owner_id']
            key = 'builtin-memo:' + hashlib.sha256(owner.encode()).hexdigest()[:24]
            existing = AgentTask.objects.select_for_update().filter(pk=key).first()
            if existing:
                return self.update(existing, validated_data)
            from memos.models import MemoCaptureAuthorization
            enabled = validated_data.pop('enabled', False)
            validated_data['id'] = key
            validated_data['enabled'] = False
            task = super().create(validated_data)
            MemoCaptureAuthorization.objects.update_or_create(pk=task.pk, defaults={'enabled': enabled})
            self.initialize_task(task)
            return task
        if validated_data.get('task_kind') in ('post_interaction', 'post_publish', 'travel', 'farm', 'market', 'investment', 'cooking', 'alchemy', 'blacksmith', 'exploration'):
            from .agent_world.builtin_tasks import POST_INTERACTION_ID, POST_PUBLISH_ID, TRAVEL_ID, FARM_ID, MARKET_ID, INVESTMENT_ID, COOKING_ID, ALCHEMY_ID, BLACKSMITH_ID, EXPLORATION_ID
            kind = validated_data['task_kind']
            builtin_id = {'post_publish': POST_PUBLISH_ID, 'post_interaction': POST_INTERACTION_ID, 'travel': TRAVEL_ID, 'farm': FARM_ID, 'market': MARKET_ID, 'investment': INVESTMENT_ID, 'cooking': COOKING_ID, 'alchemy': ALCHEMY_ID, 'blacksmith': BLACKSMITH_ID, 'exploration': EXPLORATION_ID}[kind]
            # 兼容此前保存的配置；首次保存采用固定标识，重复提交不创建第二个入口。
            candidates = AgentTask.objects.select_for_update().filter(task_kind=kind)
            if kind == 'exploration':
                import hashlib
                owner=validated_data['exploration_config']['owner_id']
                builtin_id='builtin-explore:'+hashlib.sha256(owner.encode()).hexdigest()[:24]
                candidates=candidates.filter(exploration_config__owner_id=owner)
            if kind == 'cooking':
                import hashlib
                owner = validated_data['cooking_config']['owner_id']
                builtin_id = 'builtin-cook:' + hashlib.sha256(owner.encode()).hexdigest()[:24]
                candidates = candidates.filter(cooking_config__owner_id=owner)
            if kind == 'alchemy':
                import hashlib
                owner = validated_data['alchemy_config']['owner_id']
                builtin_id = 'builtin-alchemy:' + hashlib.sha256(owner.encode()).hexdigest()[:24]
                candidates = candidates.filter(alchemy_config__owner_id=owner)
            if kind == 'blacksmith':
                import hashlib
                owner = validated_data['blacksmith_config']['owner_id']
                builtin_id = 'builtin-smith:' + hashlib.sha256(owner.encode()).hexdigest()[:24]
                candidates = candidates.filter(blacksmith_config__owner_id=owner)
            if kind == 'investment':
                import hashlib
                owner = validated_data['investment_config']['owner_id']
                # Keep the owner-scoped ID within AgentTask.id's 40-character limit.
                builtin_id = 'builtin-invest:' + hashlib.sha256(owner.encode()).hexdigest()[:24]
                candidates = candidates.filter(investment_config__owner_id=owner)
            if kind == 'market':
                import hashlib
                owner = validated_data['market_config']['owner_id']
                builtin_id = 'builtin-market:' + hashlib.sha256(owner.encode()).hexdigest()[:24]
                candidates = candidates.filter(market_config__owner_id=owner)
            task = candidates.first()
            if task is None:
                task, created = AgentTask.objects.get_or_create(pk=builtin_id, defaults=validated_data)
                if not created:
                    task = super().update(task, validated_data)
            else:
                if kind == 'blacksmith' and 'enabled' not in self.initial_data:
                    validated_data.pop('enabled', None)
                task = super().update(task, validated_data)
        else:
            task = super().create(validated_data)
        self.initialize_task(task)
        return task

    @farm_guarded
    @transaction.atomic
    def update(self, instance, validated_data):
        if instance.task_kind == 'memo_capture':
            from memos.models import MemoCaptureAuthorization
            if 'enabled' in validated_data:
                MemoCaptureAuthorization.objects.update_or_create(pk=instance.pk, defaults={'enabled': validated_data.pop('enabled')})
            validated_data['enabled'] = False
        task = super().update(instance, validated_data)
        self.initialize_task(task)
        return task

    @staticmethod
    def initialize_task(task):
        if task.task_kind == 'cooking':
            from .agent_world.cooking_queries import validate_actor
            try:
                for actor in task.agent_ids or ([task.agent_id] if task.agent_id else []):
                    validate_actor(task.cooking_config['owner_id'], actor)
            except ValueError as exc:
                raise serializers.ValidationError({'agents': str(exc)}) from exc
        if task.task_kind == 'alchemy':
            from .agent_world.alchemy_queries import validate_actor
            try:
                for actor in task.agent_ids or ([task.agent_id] if task.agent_id else []):
                    validate_actor(task.alchemy_config['owner_id'], actor)
            except ValueError as exc:
                raise serializers.ValidationError({'agents': str(exc)}) from exc
        if task.task_kind == 'blacksmith':
            from .agent_world.blacksmith_candidates import validate_actor
            try:
                for actor in task.agent_ids or ([task.agent_id] if task.agent_id else []):
                    validate_actor(task.blacksmith_config['owner_id'], actor)
            except ValueError as exc:
                raise serializers.ValidationError({'agents': str(exc)}) from exc
        if task.task_kind == 'investment':
            from .agent_world.investment_service import validate_agents, account_for
            from .agent_world.investment_sync import checkpoint
            ids = task.agent_ids or [task.agent_id]
            try:
                validate_agents(task.investment_config['owner_id'], ids)
                for agent in Agent.objects.filter(pk__in=ids):
                    account_for(task.investment_config['owner_id'], agent)
                checkpoint(task.investment_config['owner_id'])
            except ValueError as exc:
                raise serializers.ValidationError({'agents':str(exc)}) from exc
        if task.task_kind == 'market':
            from .agent_world.market_sessions import validate_market_agents, cleanup
            try:
                validate_market_agents(task.market_config['owner_id'], task.agent_ids or [task.agent_id])
            except ValueError as exc:
                raise serializers.ValidationError({'agents':str(exc)}) from exc
            cleanup()
            # 市场自动化开关以生活配置为执行依据，任务配置只作为同一账号的编辑入口。
            from .agent_world.life_models import LifeConfig
            automation = task.market_config.get('market_automation_v2')
            config = LifeConfig.objects.filter(pk=task.market_config['owner_id']).first()
            if config is not None and type(automation) is bool \
                    and config.settings.get('market_automation_v2', False) != automation:
                config.settings = {**config.settings, 'market_automation_v2': automation}
                config.save(update_fields=['settings'])
        if task.task_kind in ('post_interaction', 'post_publish', 'travel', 'farm', 'market', 'investment', 'cooking', 'alchemy', 'blacksmith', 'exploration'):
            from .agent_world.action_schedule import initialize
            initialize(task)
            if task.task_kind == 'farm':
                from .agent_world.farm_service import ensure_farms
                from .agent_world.investment_service import validate_agents
                try:
                    validate_agents(task.farm_config['owner_id'], task.agent_ids or [task.agent_id])
                except ValueError as exc:
                    raise serializers.ValidationError({'agents':str(exc)}) from exc
                ensure_farms(task)
        else:
            from .agent_random_schedule import initialize_runtime
            initialize_runtime(task)

    def validate_random_count(self, value):
        if value < 1:
            raise serializers.ValidationError('执行次数必须为正整数')
        return value

    def validate_mcp_tool_scope(self, value):
        if value is None:
            return None
        if not isinstance(value, dict) or len(value) > 100:
            raise serializers.ValidationError('MCP 工具范围必须是服务 ID 到工具名称数组的对象')
        normalized = {}
        total_tools = 0
        for server_id, names in value.items():
            if not isinstance(server_id, str) or not server_id.strip() or len(server_id) > 40:
                raise serializers.ValidationError('MCP 服务 ID 无效')
            if not isinstance(names, list) or len(names) > 200:
                raise serializers.ValidationError('每个 MCP 服务的工具范围必须是名称数组')
            normalized_server_id = server_id.strip()
            if normalized_server_id in normalized:
                raise serializers.ValidationError('MCP 服务 ID 不能重复')
            if any(not isinstance(name, str) or not name.strip() or len(name) > 255 for name in names):
                raise serializers.ValidationError('MCP 工具名称无效')
            if len(set(names)) != len(names):
                raise serializers.ValidationError('MCP 工具范围不能包含重复名称')
            total_tools += len(names)
            if total_tools > 1000:
                raise serializers.ValidationError('MCP 工具范围最多包含 1000 个工具')
            normalized[normalized_server_id] = names
        return normalized

    def validate_random_allocations(self, value):
        if not isinstance(value, dict) or any(type(count) is not int or count < 0 for count in value.values()):
            raise serializers.ValidationError('Agent 分配次数必须为非负整数')
        return value

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("任务名称不能为空")
        return value

    def validate_interval_minutes(self, value):
        if value < 1:
            raise serializers.ValidationError("间隔分钟必须大于 0")
        return value

    def validate_model(self, value):
        if value is not None and value.type != 'chat':
            raise serializers.ValidationError('任务执行模型必须是对话模型')
        return value

    def validate(self, attrs):
        kind = attrs.get('task_kind', getattr(self.instance, 'task_kind', 'custom'))
        if kind == 'fishing':
            raise serializers.ValidationError('钓鱼能力请通过世界管理中的钓鱼设置修改')
        if kind == 'lottery':
            raise serializers.ValidationError('大乐透能力请通过世界管理中的大乐透设置修改')
        if self.instance and kind != self.instance.task_kind:
            raise serializers.ValidationError({'task_kind': '已有任务不能改变类型，请新建任务'})
        if kind == 'custom':
            if self.instance is None and 'mcp_tool_scope' not in attrs:
                attrs['mcp_tool_scope'] = {}
        elif attrs.get('mcp_tool_scope') is not None:
            raise serializers.ValidationError({'mcp_tool_scope': '只有自定义任务可以配置 MCP 工具范围'})
        if kind in ('post_interaction', 'post_publish', 'travel', 'farm', 'market', 'investment', 'cooking', 'alchemy', 'blacksmith', 'exploration'):
            from .agent_world.builtin_tasks import POST_INTERACTION_NAME, POST_PUBLISH_NAME, TRAVEL_NAME, FARM_NAME, MARKET_NAME, INVESTMENT_NAME, COOKING_NAME, ALCHEMY_NAME, BLACKSMITH_NAME, EXPLORATION_NAME
            attrs['name'] = {'post_publish': POST_PUBLISH_NAME, 'post_interaction': POST_INTERACTION_NAME, 'travel': TRAVEL_NAME, 'farm': FARM_NAME, 'market': MARKET_NAME, 'investment': INVESTMENT_NAME, 'cooking': COOKING_NAME, 'alchemy': ALCHEMY_NAME, 'blacksmith': BLACKSMITH_NAME, 'exploration': EXPLORATION_NAME}[kind]
            if self.instance is None:
                attrs.setdefault('enabled', False)
                if kind == 'blacksmith' and 'enabled' not in self.initial_data:
                    attrs['enabled'] = False
            attrs.update(execution_mode='serial', random_allocations={}, followup_enabled=False, followup_agent=None)
            if attrs.get('trigger', getattr(self.instance, 'trigger', '定时任务')) not in ('定时任务', '手动执行'):
                raise serializers.ValidationError({'trigger': '系统任务仅支持自动调度或手动执行'})
            if attrs.get('schedule_mode', getattr(self.instance, 'schedule_mode', 'fixed')) == 'fixed':
                attrs['schedule_type'] = 'interval'
        if kind == 'memo_capture':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            previous = getattr(self.instance, 'memo_config', None) or {}
            owner = get_current_user_identifier(request) if request else previous.get('owner_id')
            if not owner or (previous.get('owner_id') and previous['owner_id'] != owner):
                raise serializers.ValidationError('随手记所属账号不匹配')
            config = attrs.get('memo_config')
            if config is None:
                config = previous
            elif not isinstance(config, dict):
                raise serializers.ValidationError({'memo_config': '随手记配置必须为对象'})
            search_server_id = str(config.get('search_server_id', previous.get('search_server_id', '')) or '').strip()
            if len(search_server_id) > 40:
                raise serializers.ValidationError({'memo_config': '搜索服务标识格式不正确'})
            if search_server_id:
                from .agent_world.publish_config import search_server
                try:
                    search_server({'search_server_id': search_server_id})
                except ValueError as exc:
                    raise serializers.ValidationError({'memo_config': str(exc)}) from exc
            enable_kb = config.get('enable_knowledge_base', previous.get('enable_knowledge_base', True))
            if not isinstance(enable_kb, bool):
                raise serializers.ValidationError({'memo_config': '知识库对照开关必须为布尔值'})
            attrs.update(name='随手记',
                         memo_config={'owner_id': owner, 'search_server_id': search_server_id,
                                      'enable_knowledge_base': enable_kb},
                         execution_mode='serial', schedule_mode='random', random_period='weekly',
                         random_allocations={}, trigger='定时任务', followup_enabled=False, followup_agent=None)
            if self.instance is None:
                attrs.setdefault('enabled', False)
                attrs.setdefault('random_count', 3)
        if kind == 'investment':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            previous = getattr(self.instance, 'investment_config', {})
            owner = get_current_user_identifier(request) if request else previous.get('owner_id')
            if not owner or (previous.get('owner_id') and previous['owner_id'] != owner):
                raise serializers.ValidationError({'investment_config':'投资任务需要有效的所属账号'})
            config = attrs.get('investment_config', previous)
            if not isinstance(config, dict):
                raise serializers.ValidationError({'investment_config':'投资配置必须为对象'})
            server_id = config.get('search_server_id', '')
            if server_id:
                from .agent_world.publish_config import search_server
                try: search_server({'search_server_id':server_id})
                except ValueError as exc: raise serializers.ValidationError({'investment_config':str(exc)}) from exc
            attrs['investment_config'] = {'owner_id':owner,'search_server_id':server_id}
            if self.instance is None: attrs.setdefault('interval_minutes',60)
        if kind == 'exploration':
            from utils.drf_utils import get_current_user_identifier
            request=self.context.get('request')
            previous=getattr(self.instance,'exploration_config',{})
            owner=get_current_user_identifier(request) if request else previous.get('owner_id')
            if not owner or (previous.get('owner_id') and previous['owner_id']!=owner):
                raise serializers.ValidationError({'exploration_config':'探索任务需要有效所属账号'})
            attrs['exploration_config']={'owner_id':owner}
        if kind == 'cooking':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            previous = getattr(self.instance, 'cooking_config', {})
            owner = get_current_user_identifier(request) if request else previous.get('owner_id')
            if not owner or (previous.get('owner_id') and previous['owner_id'] != owner):
                raise serializers.ValidationError({'cooking_config': '烹饪任务需要有效所属账号'})
            attrs['cooking_config'] = {'owner_id': owner}
        if kind == 'alchemy':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            previous = getattr(self.instance, 'alchemy_config', {})
            owner = get_current_user_identifier(request) if request else previous.get('owner_id')
            if not owner or (previous.get('owner_id') and previous['owner_id'] != owner):
                raise serializers.ValidationError({'alchemy_config': '炼金任务需要有效所属账号'})
            attrs['alchemy_config'] = {'owner_id': owner}
        if kind == 'blacksmith':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            previous = getattr(self.instance, 'blacksmith_config', {})
            owner = get_current_user_identifier(request) if request else previous.get('owner_id')
            if not owner or (previous.get('owner_id') and previous['owner_id'] != owner):
                raise serializers.ValidationError({'blacksmith_config': '打造任务需要有效所属账号'})
            attrs['blacksmith_config'] = {'owner_id': owner}
        if kind == 'farm':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            owner = get_current_user_identifier(request) if request else getattr(self.instance, 'farm_config', {}).get('owner_id')
            if not owner:
                raise serializers.ValidationError({'farm_config': '农场配置需要所属用户'})
            previous = getattr(self.instance, 'farm_config', {}).get('owner_id')
            if previous and owner != previous:
                raise serializers.ValidationError({'farm_config': '无权更改其他用户的农场任务'})
            attrs['farm_config'] = {'owner_id': owner}
            if self.instance is None:
                attrs.setdefault('interval_minutes', 30)
        if kind == 'market':
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            previous = getattr(self.instance, 'market_config', {}).get('owner_id')
            owner = get_current_user_identifier(request) if request else previous
            if not owner or (previous and owner != previous):
                raise serializers.ValidationError({'market_config': '市场任务需要有效的所属账号'})
            from .decision.config import market_config
            try:
                decision = market_config(attrs.get('market_config', {}), getattr(self.instance, 'market_config', {}))
            except ValueError as exc:
                raise serializers.ValidationError({'market_config': str(exc)}) from exc
            attrs['market_config'] = {'owner_id': owner, **decision}
            if self.instance is None:
                attrs.setdefault('interval_minutes', 60)
        if kind == 'travel' and self.instance is None:
            attrs.setdefault('schedule_mode', 'random')
            attrs.setdefault('random_period', 'weekly')
            attrs.setdefault('random_count', 1)
        if kind == 'post_publish':
            if self.instance is None:
                attrs.setdefault('schedule_mode', 'random')
                attrs.setdefault('random_period', 'daily')
                attrs.setdefault('random_count', 1)
            from .agent_world.publish_config import PublishConfigSerializer
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            saved_config = getattr(self.instance, 'publish_config', {})
            config_input = attrs.get('publish_config', saved_config)
            if self.instance and config_input == saved_config and attrs.get('enabled') is False:
                attrs['publish_config'] = saved_config
            else:
                config = PublishConfigSerializer(data=attrs.get('publish_config', getattr(self.instance, 'publish_config', {})),
                    context={'previous': getattr(self.instance, 'publish_config', {}),
                             'owner_id': get_current_user_identifier(request) if request else None})
                try:
                    config.is_valid(raise_exception=True)
                except ValueError as exc:
                    raise serializers.ValidationError({'publish_config': str(exc)}) from exc
                attrs['publish_config'] = config.validated_data
        if self.instance and attrs.get('schedule_mode', self.instance.schedule_mode) != self.instance.schedule_mode:
            attrs['world_state'] = {key: value for key, value in (self.instance.world_state or {}).items() if key != 'schedule'}
        if kind in ('post_interaction','post_publish','travel','farm','market','investment','cooking') and self.context.get('request'):
            from .agent_world.life_config import config_for
            from utils.drf_utils import get_current_user_identifier
            owner=get_current_user_identifier(self.context['request'])
            configured=config_for(owner).settings.get('agent_ids',[])
            if configured:
                previous = set(self.instance.agent_ids or [self.instance.agent_id]) if self.instance else set()
                archived = set(Agent.objects.filter(pk__in=configured, archived_at__isnull=False).values_list('pk', flat=True))
                attrs['agent_ids'] = [key for key in configured if key not in archived or key in previous]
            if kind=='post_interaction':attrs['world_state']={**getattr(self.instance,'world_state',{}),**attrs.get('world_state',{}),'owner_id':owner}
        agent_ids = attrs.get('agent_ids')
        followup = attrs.get('followup_agent')
        if followup and followup.archived and (not self.instance or self.instance.followup_agent_id != followup.pk):
            raise serializers.ValidationError({'followup_agent': '后续居民已归档，请先恢复'})
        selected_agent = attrs.get('agent') or getattr(self.instance, 'agent', None)

        if agent_ids is not None:
            cleaned_agent_ids = []
            for agent_id in agent_ids:
                agent_id = str(agent_id).strip()
                if agent_id and agent_id not in cleaned_agent_ids:
                    cleaned_agent_ids.append(agent_id)
            if not cleaned_agent_ids:
                raise serializers.ValidationError({"agents": "请至少选择一个 Agent"})
            existing_agents = list(Agent.objects.filter(id__in=cleaned_agent_ids))
            existing_ids = {agent.id for agent in existing_agents}
            missing_ids = [agent_id for agent_id in cleaned_agent_ids if agent_id not in existing_ids]
            if missing_ids:
                raise serializers.ValidationError({"agents": f"Agent 不存在：{', '.join(missing_ids)}"})
            previous_ids = set(self.instance.agent_ids or [self.instance.agent_id]) if self.instance else set()
            archived_added = [agent.name for agent in existing_agents if agent.archived and agent.pk not in previous_ids]
            if archived_added:
                raise serializers.ValidationError({'agents': '不能新增归档居民绑定：' + '、'.join(archived_added)})
            attrs['agent_ids'] = cleaned_agent_ids
            first_agent = next(agent for agent in existing_agents if agent.id == cleaned_agent_ids[0])
            attrs['agent'] = first_agent
        elif selected_agent and not getattr(self.instance, 'agent_ids', None):
            if selected_agent.archived and (not self.instance or self.instance.agent_id != selected_agent.pk):
                raise serializers.ValidationError({'agent': '居民已归档，请先恢复'})
            attrs['agent_ids'] = [selected_agent.id]

        if kind == 'market':
            from .agent_world.market_sessions import validate_market_agents
            ids = attrs.get('agent_ids', getattr(self.instance, 'agent_ids', [])) or ([selected_agent.id] if selected_agent else [])
            try:
                validate_market_agents(attrs['market_config']['owner_id'], ids)
            except ValueError as exc:
                raise serializers.ValidationError({'agents':str(exc)}) from exc

        mode = attrs.get('schedule_mode', getattr(self.instance, 'schedule_mode', 'fixed'))
        if mode == 'random':
            trigger = attrs.get('trigger', getattr(self.instance, 'trigger', '定时任务'))
            if trigger != '定时任务':
                raise serializers.ValidationError({'schedule_mode': '周期随机仅适用于定时任务'})
            count = attrs.get('random_count', getattr(self.instance, 'random_count', 1))
            allocations = attrs.get('random_allocations', getattr(self.instance, 'random_allocations', {}))
            ids = attrs.get('agent_ids', getattr(self.instance, 'agent_ids', [])) or ([selected_agent.id] if selected_agent else [])
            execution_mode = attrs.get('execution_mode', getattr(self.instance, 'execution_mode', 'parallel'))
            if allocations and execution_mode == 'serial':
                if set(allocations) - set(ids):
                    raise serializers.ValidationError({'random_allocations': '分配包含未选择的 Agent'})
                if not 0 < sum(allocations.values()) <= count:
                    raise serializers.ValidationError({'random_allocations': '分配总次数必须大于 0 且不能超过任务总次数'})

        if kind == 'travel':
            from .agent_world.travel_config import TravelConfigSerializer
            from utils.drf_utils import get_current_user_identifier
            request = self.context.get('request')
            saved = getattr(self.instance, 'travel_config', {})
            if self.instance and attrs.get('enabled') is False and attrs.get('travel_config', saved) == saved:
                attrs['travel_config'] = saved
            else:
                config = TravelConfigSerializer(data=attrs.get('travel_config', saved), context={
                    'previous': saved, 'owner_id': get_current_user_identifier(request) if request else None,
                    'model_id': getattr(attrs.get('model', getattr(self.instance, 'model', None)), 'pk', None),
                    'enabled': attrs.get('enabled', getattr(self.instance, 'enabled', False)),
                    'agent_ids': [] if request else attrs.get('agent_ids', getattr(self.instance, 'agent_ids', []))})
                config.is_valid(raise_exception=True)
                attrs['travel_config'] = config.validated_data
        notify_enabled = attrs.get('notify_enabled', getattr(self.instance, 'notify_enabled', False))
        notify_webhook_url = attrs.get('notify_webhook_url', getattr(self.instance, 'notify_webhook_url', ''))
        if notify_enabled and not notify_webhook_url:
            raise serializers.ValidationError({"notify_webhook_url": "请填写 Webhook 地址"})

        followup_enabled = attrs.get('followup_enabled', getattr(self.instance, 'followup_enabled', False))
        followup_agent = attrs.get('followup_agent', getattr(self.instance, 'followup_agent', None))
        selected_ids = attrs.get('agent_ids', getattr(self.instance, 'agent_ids', [])) or []
        if followup_enabled and not followup_agent:
            raise serializers.ValidationError({'followup_agent': '请选择后续 Agent'})
        if followup_enabled and followup_agent and followup_agent.id in selected_ids:
            raise serializers.ValidationError({'followup_agent': '后续 Agent 不能与主执行 Agent 重复'})
        return attrs


class AgentRunUsageListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        from .token_usage.queries import record_summaries
        records = list(data.all() if hasattr(data, 'all') else data)
        self.context['token_usage_summaries'] = record_summaries([row.pk for row in records], self.context.get('request'))
        failed_exploration_ids = [row.pk for row in records if row.status == 'failed' and row.task_name == '迷宫探索']
        if failed_exploration_ids:
            from utils.drf_utils import get_current_user_identifier
            from .agent_world.combat.explorations import EXECUTION_COMPLETED
            from .agent_world.combat.models import Exploration
            owner = get_current_user_identifier(self.context['request']) if self.context.get('request') else ''
            runs = Exploration.objects.filter(
                record_id__in=failed_exploration_ids, ended_at__isnull=False,
                status__in=EXECUTION_COMPLETED,
            )
            if owner:
                runs = runs.filter(owner_id=owner)
            self.context['settled_exploration_record_ids'] = set(runs.values_list('record_id', flat=True))
        else:
            self.context['settled_exploration_record_ids'] = set()
        return super().to_representation(records)


class AgentRunRecordSerializer(serializers.ModelSerializer):
    token_usage = serializers.SerializerMethodField()
    chain_token_usage = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    def get_status(self, record):
        if record.status != 'failed' or record.task_name != '迷宫探索':
            return record.status
        settled_ids = self.context.get('settled_exploration_record_ids')
        if settled_ids is not None:
            return 'success' if record.pk in settled_ids else record.status
        from utils.drf_utils import get_current_user_identifier
        from .agent_world.combat.explorations import EXECUTION_COMPLETED
        from .agent_world.combat.models import Exploration
        runs = Exploration.objects.filter(
            record_id=record.pk, ended_at__isnull=False, status__in=EXECUTION_COMPLETED,
        )
        request = self.context.get('request')
        if request:
            runs = runs.filter(owner_id=get_current_user_identifier(request))
        return 'success' if runs.exists() else record.status

    def get_token_usage(self, record):
        from .token_usage.queries import record_summaries
        cached = self.context.get('token_usage_summaries')
        if cached is not None:
            return cached[record.pk]
        return record_summaries([record.pk], self.context.get('request'))[record.pk]

    def get_chain_token_usage(self, record):
        if getattr(self.context.get('view'), 'action', 'retrieve') != 'retrieve':
            return None
        from .token_usage.queries import visible_usage, total
        root = record.parent_record_id or record.pk
        keys = list(AgentRunRecord.objects.filter(Q(pk=root) | Q(parent_record_id=root)).values_list('pk', flat=True))
        return total(visible_usage(self.context.get('request')).filter(record_key__in=keys))

    travel_progress = serializers.SerializerMethodField()

    def get_travel_progress(self, record):
        journey_id = (record.random_context or {}).get('journey_id')
        if not journey_id or getattr(self.context.get('view'), 'action', 'retrieve') != 'retrieve':
            return None
        from .agent_world.travel_models import TravelJourney, TravelRuntime
        journey = TravelJourney.objects.filter(pk=journey_id).first()
        if not journey:
            return None
        runtime = TravelRuntime.objects.filter(pk=journey_id).first()
        return {'journey_id': journey_id, 'status': journey.status, 'phase': journey.phase,
            'updated_at': journey.updated_at, 'next_at': runtime.next_at if runtime else None,
            'attempts': runtime.attempts if runtime else 0, 'authorized': bool(runtime and runtime.authorized)}

    class Meta:
        list_serializer_class = AgentRunUsageListSerializer
        model = AgentRunRecord
        fields = [
            'token_usage', 'chain_token_usage',
            'id',
            'task',
            'task_name',
            'agent',
            'agent_name',
            'agent_runs',
            'random_context',
            'travel_progress',
            'trigger',
            'status',
            'started_at',
            'duration',
            'summary',
            'output',
            'steps',
            'parent_record',
            'source_agent',
            'followup_depth',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'random_context', 'parent_record', 'source_agent', 'followup_depth', 'created_at', 'updated_at']


class AgentActivitySerializer(serializers.ModelSerializer):
    rating = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()
    type = serializers.CharField(source='activity_type', read_only=True)
    agent = serializers.SerializerMethodField()
    run_record_id = serializers.CharField(source='run_record.id', read_only=True, allow_null=True)
    output_preview = serializers.SerializerMethodField()
    artifact = serializers.SerializerMethodField()

    class Meta:
        model = AgentActivity
        fields = [
            'id', 'type', 'status', 'agent', 'title', 'summary', 'current_action',
            'occurred_at', 'run_record_id', 'output_preview', 'artifact', 'rating',
        ]

    def get_agent(self, obj):
        if not obj.agent:
            from .agent_history import historical_activity_author
            return historical_activity_author(obj)
        return {'id': obj.agent.id, 'name': obj.agent.name, 'avatar': obj.agent.avatar}

    def get_rating(self, obj):
        from .agent_activity_presentation import activity_rating
        return activity_rating(obj)

    def get_title(self, obj):
        from .agent_activity_presentation import activity_title
        return activity_title(obj)

    def get_output_preview(self, obj):
        metadata = obj.metadata if isinstance(obj.metadata, dict) else {}
        preview = str(metadata.get('outputPreview') or '').strip()
        if preview:
            return preview
        if not obj.run_record or not obj.agent_id:
            return ''
        runs = obj.run_record.agent_runs if isinstance(obj.run_record.agent_runs, list) else []
        for run in runs:
            if isinstance(run, dict) and run.get('agent') == obj.agent_id:
                return str(run.get('content') or '').strip()[:300]
        return ''

    def get_artifact(self, obj):
        if not obj.artifact_kind or not obj.artifact_article_id:
            return None
        return {
            'kind': obj.artifact_kind,
            'id': obj.artifact_id,
            'articleId': obj.artifact_article_id,
            'collId': obj.artifact_coll_id,
            'title': obj.artifact_title,
        }


class BindingSerializer(serializers.ModelSerializer):
    class Meta:
        model = GeoBinding
        fields = ['geoname_id', 'country_code', 'geoname_name', 'original_name', 'admin_name']


class GeoLocationSerializer(serializers.ModelSerializer):
    bindings = BindingSerializer(many=True, read_only=True)
    photo_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = GeoLocation
        fields = ['id', 'country', 'city', 'latitude', 'longitude', 'bindings', 'photo_count', 'created_at', 'updated_at']
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate_country(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("国家不能为空")
        return value

    def validate_city(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("城市不能为空")
        return value

    def validate_latitude(self, value):
        if value < -90 or value > 90:
            raise serializers.ValidationError("纬度必须在 -90 到 90 之间")
        return value

    def validate_longitude(self, value):
        if value < -180 or value > 180:
            raise serializers.ValidationError("经度必须在 -180 到 180 之间")
        return value

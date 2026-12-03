"""Opt-in attribution; no database access for unrelated model calls."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import wraps
import inspect
import time

_scope = ContextVar('agent_token_usage', default=None)


def usage_context() -> dict | None:
    return _scope.get()


@contextmanager
def usage_scope(*, agent=None, task=None, record=None, purpose: str | None = None, phase: str | None = None,
                owner_id: str | None = None, capture_content: bool | None = None):
    details = dict(_scope.get() or {})
    for prefix, obj in (('agent', agent), ('task', task), ('record', record)):
        if obj is not None:
            details[prefix + '_key'] = str(obj.pk)
            if prefix != 'record':
                details[prefix + '_name'] = obj.name
    if task is not None:
        from system_settings.agent_world.life_config import task_owner
        details['owner_key'] = str(task_owner(task) or '')
    if owner_id is not None:
        details['owner_key'] = str(owner_id)
    if purpose is not None:
        details['purpose'] = purpose
    if phase is not None:
        details['phase'] = phase
    if capture_content is not None:
        details['capture_content'] = capture_content
    token = _scope.set(details)
    try:
        yield
    finally:
        _scope.reset(token)


def attributed(purpose: str):
    """Attribution must remain active while generators execute on their worker."""
    def decorate(function):
        signature = inspect.signature(function)
        def scope(args, kwargs):
            values = signature.bind(*args, **kwargs).arguments
            agent, task, record = (values.get(key) for key in ('agent', 'task', 'record'))
            memory = values.get('memory')
            if memory is not None:
                agent = memory.agent
            journey = values.get('journey')
            if journey is not None:
                agent, task = journey.agent, journey.task
                from system_settings.models import AgentRunRecord
                record = AgentRunRecord.objects.filter(random_context__journey_id=journey.pk).first()
            if agent is None and task is None and usage_context() is None:
                return nullcontext()
            parent_purpose = (usage_context() or {}).get('purpose')
            resolved_purpose = parent_purpose if parent_purpose == 'task' or (purpose == 'planning' and parent_purpose) else purpose
            return usage_scope(agent=agent, task=task, record=record if purpose == 'task' else None,
                               purpose=resolved_purpose, phase=function.__name__)
        if inspect.isgeneratorfunction(function):
            @wraps(function)
            def generator(*args, **kwargs):
                with scope(args, kwargs):
                    yield from function(*args, **kwargs)
            return generator
        @wraps(function)
        def wrapped(*args, **kwargs):
            with scope(args, kwargs):
                return function(*args, **kwargs)
        return wrapped
    return decorate


def sdk_retries(default: int = 1) -> int:
    return 0 if usage_context() is not None else default


def create_completion(client, config: dict, *, retries: int = 1, **parameters):
    return _create_tracked(client.chat.completions.create, config, retries=retries, chat=True, **parameters)


def create_response(client, config: dict, *, retries: int = 1, **parameters):
    """Record each Responses API attempt using the same attribution as chat."""
    if parameters.get('stream'):
        raise ValueError('Responses 流式用量采集尚未接入')
    return _create_tracked(client.responses.create, config, retries=retries, chat=False, **parameters)


def _create_tracked(create, config: dict, *, retries: int, chat: bool, **parameters):
    if usage_context() is None:
        return create(**parameters)
    from openai import APIConnectionError, APIStatusError
    from system_settings.token_usage.capture import Capture
    for attempt in range(1, retries + 2):
        if chat and parameters.get('stream') and config.get('provider_type') in ('OpenAi', 'DeepSeek', 'MiniMax', 'NewAPI'):
            parameters['stream_options'] = {'include_usage': True}
        capture = Capture(config, attempt=attempt)
        if hasattr(capture, 'set_request'):
            capture.set_request(parameters)
        try:
            response = create(**parameters)
            if parameters.get('stream'):
                return TrackedStream(response, capture)
            if hasattr(capture, 'set_response'):
                capture.set_response(response)
            capture.usage(getattr(response, 'usage', None))
            status = getattr(response, 'status', None) if not chat else None
            capture.finish('failed' if not chat and status != 'completed' else 'success')
            return response
        except BaseException as exc:
            capture.finish('failed', error=exc)
            retry = isinstance(exc, APIConnectionError) or (
                isinstance(exc, APIStatusError) and (
                    exc.response.headers.get('x-should-retry') == 'true' or exc.status_code in (408, 409, 429) or exc.status_code >= 500
                ) and exc.response.headers.get('x-should-retry') != 'false'
            )
            if attempt > retries or not retry:
                raise
            # Match the SDK's short backoff; honor capped provider retry-after.
            delay = .5
            if isinstance(exc, APIStatusError):
                try:
                    requested = float(exc.response.headers.get('retry-after', '0'))
                    if 0 < requested <= 60:
                        delay = requested
                except ValueError:
                    pass
            time.sleep(delay)


class TrackedStream:
    def __init__(self, stream, capture):
        self.stream, self.capture = stream, capture
        self.finished = False
        self.output_parts = []

    def _finish(self, status: str, error: BaseException | None = None) -> None:
        if self.finished:
            return
        if hasattr(self.capture, 'set_response'):
            self.capture.set_response({'content': ''.join(self.output_parts)})
        self.capture.finish(status, error=error)
        self.finished = True

    def __iter__(self):
        terminal = False
        try:
            for chunk in self.stream:
                self.capture.usage(getattr(chunk, 'usage', None))
                for choice in getattr(chunk, 'choices', []):
                    delta = getattr(choice, 'delta', None)
                    content = getattr(delta, 'content', None)
                    if isinstance(content, str):
                        self.output_parts.append(content)
                    terminal = terminal or bool(getattr(choice, 'finish_reason', None))
                yield chunk
            self._finish('success' if terminal else 'interrupted')
        except BaseException as exc:
            self._finish('interrupted', error=exc)
            raise

    def close(self):
        try:
            self.stream.close()
        finally:
            if not self.finished:
                self._finish('interrupted')

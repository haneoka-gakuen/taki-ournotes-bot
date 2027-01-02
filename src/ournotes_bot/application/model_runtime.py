# L3: Native chat orchestration, current permits and exact usage ownership.
# Effects: Native dispatch and settlement, including repricing a protected chat reply before send.
# Observations: Bounded transport metadata correlated by request/attempt, without bodies or secrets.
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import logging
import re
import time
import uuid

from ..domain.model_calls import ModelError, Usage, ProviderAction, require
from ..domain.knowledge import KnowledgeError
from ..sources.model_provider import NativeClient, request_body
from .query_runtime import QueryRuntime, check_query_work
from .model_config import ModelConfiguration
from .model_admin import ModelAdmin
from .usage_ledger import UsageLedger, day
from .backend_protocol import ProtocolError
from . import replies
from .chat_native_tools import TOOLS
from .chat_agent import ChatAgent
from .chat_capabilities import ChatCapabilities
from .chat_jobs import ServiceError, lightweight_profile, uses_proactive_day_accounting

logger=logging.getLogger('ournotes_bot.model_transport')

CHAT_TEMPLATE_VERSION = 'agent-chat/2'


def _without_image_urls(body):
    inputs = []
    for item in body['input']:
        if item.get('role') == 'user' and isinstance(item.get('content'), list):
            parts = [{k: v for k, v in part.items() if k != 'image_url'}
                     if part.get('type') == 'input_image' else part for part in item['content']]
            item = {**item, 'content': parts}
        inputs.append(item)
    return {**body, 'input': inputs}


def _text_bound(body):
    return len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()) + 4096


def shadow_input_bound(body, image_tokens=0) -> int:
    """Observation only. Estimate compact wire text with image data already removed."""
    wire = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
    ascii_chars = len(wire.encode('ascii', 'ignore'))
    han = len(re.findall(r'[\u3400-\u4dbf\u4e00-\u9fff]', wire))
    other_bytes = len(wire.encode()) - ascii_chars - 3 * han
    framing = 512 + 16 * len(body.get('input', body.get('messages', ()))) + 32 * len(body.get('tools', ()))
    return (3 * ascii_chars + 5 * han + 3) // 4 + other_bytes + framing + image_tokens


def provider_chat_context(body, work):
    """Count sources in the serialized wire shape without retaining their payloads."""
    current = work.request.message_id
    observed = {row.message_id for row in work.proactive.messages} if work.proactive is not None else set()
    counts = dict(current=0, observed=0, history=0, delivered=0, summary=0,
                  quote_previews=0, referenced_display=0, images=0, tool_results=0, visible_replies=0)
    ids, replies = set(), []
    for item in body.get('input', body.get('messages', [])):
        role = item.get('role')
        if role == 'tool' or item.get('type') == 'function_call_output':
            counts['tool_results'] += 1
        if role not in ('user', 'assistant'):
            continue
        content = item.get('content')
        if isinstance(content, list):
            counts['images'] += sum(part.get('type') == 'input_image' for part in content)
            content = next((part.get('text') for part in content if part.get('type') == 'input_text'), None)
        if not isinstance(content, str) or not content.startswith('{'):
            continue
        try:
            row = json.loads(content)
        except (ValueError, RecursionError):
            continue
        if 'derived_summary' in row:
            counts['summary'] += 1
        if 'delivered_display' in row:
            counts['referenced_display'] += 1
        mid = row.get('message_id')
        if 'quote_preview' in row or 'quoted_text' in row or (
                mid == current and work.chat_inline_quote_preview and isinstance(row.get('text'), str)
                and '[当前消息引用的文字预览；' in row['text']):
            counts['quote_previews'] += 1
        if not isinstance(mid, str):
            continue
        ids.add(mid)
        if isinstance(row.get('reply_to'), str):
            replies.append(row['reply_to'])
        source = ('delivered' if role == 'assistant' else 'current' if mid == current else
                  'observed' if mid in observed or row.get('observed_group_context') else 'history')
        counts[source] += 1
    counts['visible_replies'] = sum(target in ids for target in replies)
    return counts


ERRORS={
    'model_not_configured':'AI 问答尚未配置；可以继续使用直接查询指令。',
    'identity_unverified':'当前身份尚未完成 AI 额度绑定；可以继续使用直接查询指令。',
    'quota_exceeded':'今天的 AI 额度已用完；直接查询和翻页仍可使用。',
    'knowledge_revoked':'依据资料已变化，这次回答已停止。请重新提问。',
    'context_expired':'上次话题已过期，请重新说明问题。',
    'invalid_argument':'这次未能正确解析查询条件，查询已停止。可用 /帮助 选择对应的直接查询指令。',
    'tool_arguments_invalid':'这次生成的查询参数不符合要求，查询已停止。可用 /帮助 选择对应的直接查询指令。',
    'model_no_evidence':'这次回答没有取得可核对的资料，未能显示。可以查询歌曲、谱面、卡牌，或询问已审核的 ON 玩法与规则。',
    'model_response_too_long':'这次生成的回答过长，未能显示；没有追加模型调用。',
    'knowledge_server_unsupported':'百科资料目前支持日服和国际服；其他区服的规则暂时无法据此确认。',
    'knowledge_server_ambiguous':'这次百科查询同时指定了日服和国际服，请分开询问两服。',
    'query_server_unsupported':'这项查询目前只支持日服，暂不能查询指定区服。',
    'query_server_mismatch':'这次解析的区服与问题不一致，已停止查询，避免返回错误区服的资料。',
    'query_date_mismatch':'这次解析的日期条件与问题不一致，已停止查询，避免返回错误日期的资料。',
    'query_version_mismatch':'这次解析的版本条件与问题不一致，已停止查询，避免用其他版本的资料回答。',
    'query_entity_mismatch':'这次解析的查询对象与问题不一致，已停止查询。可以使用名称或 ID 通过直接指令查询。',
    'query_difficulty_ambiguous':'这句话包含冲突的谱面难度，请只指定一种难度。',
    'query_difficulty_mismatch':'这次解析的谱面难度与问题不一致，已停止查询。可用 /查谱面 加歌曲名和难度查询。',
    'model_protocol_error':'这次回复处理失败了。',
    'source_unavailable':'当前资料核实失败，请稍后重试。',
    'execution_timeout':'这次 AI 处理超时，请稍后重试。',
    'policy_denied':'当前策略不允许 AI 调用；可以使用直接查询指令。',
    'knowledge_scope_ambiguous':'请明确想问的游戏版本或日期。',
    'multiple_ai_requests':'需要 AI 处理的问题请分开发送。',
    'multiple_tools':'不同功能的问题请分开发送，我会逐个查询。',
    'image_capability_unverified':'当前模型的看图能力尚未验收。可以先用文字说明，或稍后重新发图。',
    'image_not_available':'这张图片当前无法读取，请重新发送原图。',
    'image_too_large':'原图每张最多 12 MiB、2500 万像素，长边最多 16384 像素。每轮最多下载 24 MiB，请压缩或分开发送。',
    'image_count_exceeded':'每次最多能看 3 张图片，引用图也算在内。请分开发送。',
    'image_identity_mismatch':'引用图片和原消息不一致，我没能看到这张图片。请重新发送原图。',
    'image_invalid_content':'我没能读到完整的图片，请重新发送原图。',
    'image_type_mismatch':'图片格式与附件信息不符，请转成 PNG 或 JPEG 再发一次。',
    'image_metadata_mismatch':'图片尺寸或大小与附件信息不符，请重新发送原图。',
    'image_untrusted_source':'这次附件来源不在已接入的QQ图片来源中，请重新发送原图。',
    'image_unsupported_type':'请发送静态 PNG、JPEG、WebP 或 GIF 图片。GIF 只看第一帧。',
    'image_unsupported_animation':'这种动图暂时读不了，请发一张静态截图。',
    'image_invalid_metadata':'这次图片附件信息不完整，请重新发送原图。',
    'chat_capability_revoked':'联网能力或模型配置已变化，这次请求已停止。',
    'usage_unavailable':'本次额度费用尚未核实，暂时不能继续调用模型。',
    'primary_budget_exceeded':'今天的主模型预算已用完，请稍后再试。',
    'primary_budget_currency':'主模型预算要求使用美元计价的配置。',
    'fallback_not_configured':'今天的主模型预算不足，DeepSeek 备用配置尚不可用。',
    'fallback_configuration':'DeepSeek 备用配置无效，请联系管理员。',
    'fallback_configuration_changed':'模型配置已变化，请重新提问。',
    'story_revoked':'引用的剧情资料已变化，这次回答已停止，请重新提问。',
    'chat_memory_deleted':'所引用的聊天记忆已删除或到期，这次回答已停止。',
    'query_source_changed':'本轮查询资料的版本已变化，这次回答已停止，请重新提问。',
    'model_input_too_large':'本轮必要文字或图片超过当前模型输入上限，请缩短问题或分开发图。',
}


def failure(code):
    return replies.PreparedReply(ERRORS.get(code,'AI 暂时不可用，请稍后重试。'),business_status=code,
                                 parse_origin='policy',processing_route='model')


class ModelRuntime:
    def __init__(self,backend,path,*,client=None):
        self.backend=backend
        self.client=client or NativeClient(openai_proxy=getattr(backend.settings,'ai_openai_proxy',None))
        self.stopping=False
        self.task=None
        self.config=ModelConfiguration(getattr(backend.settings,'ai_profile_file',None),getattr(backend.settings,'query_ai_api_key',''),
                                       backend.instance_id,backend.app_id)
        self.usage=UsageLedger(path,backend.instance_id+'\0'+backend.app_id,
            proactive_percent=40 if getattr(backend.settings,'chat_engine','legacy')=='agent' else None,
            primary_daily_usd=getattr(backend.settings,'ai_primary_daily_usd','2.5'),
            exempt_subjects=getattr(backend.settings,'ai_quota_exempt_subjects',()))
        self.fallback=ModelConfiguration(getattr(backend.settings,'ai_fallback_profile_file',None)
            or self.usage.path.with_name('model-fallback-v1.json'),getattr(backend.settings,'fallback_ai_api_key',''),
            backend.instance_id,backend.app_id)
        self.proactive_config=ModelConfiguration(getattr(backend.settings,'ai_proactive_profile_file',None)
            or self.usage.path.with_name('model-proactive-v1.json'),getattr(backend.settings,'proactive_ai_api_key',''),
            backend.instance_id,backend.app_id)
        self.proactive_capabilities=ChatCapabilities(self.usage.path.with_name('chat-proactive-capabilities-v1.json'))
        self._dedicated_proactive=bool(getattr(backend.settings,'ai_proactive_profile_file',None))
        self.admin=ModelAdmin(self,self.usage.path.with_name('model-admin-v1.sqlite3'))
        self.proactive_capabilities.authority=self.admin.db
        self.proactive_capabilities.require_authority=True
        self.capabilities=ChatCapabilities(self.usage.path.with_name('chat-capabilities-v1.json'),self.admin.db,require_authority=True)
        if getattr(backend.settings,'chat_engine','legacy')=='agent':self.admin.migrate_chat_authorities()
        self.agent=(ChatAgent(self,self.usage.path.with_name('chat-v1.sqlite3'))
                    if getattr(backend.settings,'chat_engine','legacy')=='agent' else None)
        if self.agent:self.agent.recovery.recover()

    @property
    def proactive_role(self):
        """Report the next route without making an admin read select a model."""
        paths=(self.proactive_config.path,self.proactive_capabilities.path,
               self.usage.path.with_name('chat-proactive-services-v1.json'))
        dedicated = self._dedicated_proactive or any(path.exists() or path.is_symlink() for path in paths)
        return 'proactive' if dedicated else 'primary'

    def select_dedicated_proactive(self):
        # Both a successful save and the first use commit this process to the independent route.
        self._dedicated_proactive = True

    def dedicated_proactive(self, *, preview=False):
        dedicated = self.proactive_role == 'proactive'
        if dedicated and not preview:
            self.select_dedicated_proactive()
        return dedicated

    def proactive_snapshot(self,group_id,*,preview=False):
        primary=self.config.snapshot().for_group(group_id)
        if not self.dedicated_proactive(preview=preview):return primary
        selected=self.proactive_config.snapshot().for_group(group_id)
        require(selected.profile.price.reference_unit==primary.profile.price.reference_unit,'reference_unit_mismatch')
        # Independent limits may tighten, but never bypass the shared group's existing ceiling.
        profile=replace(selected.profile,group_daily_limit=min(primary.profile.group_daily_limit,selected.profile.group_daily_limit),
            group_rate_requests=min(primary.profile.group_rate_requests,selected.profile.group_rate_requests),
            rate_window_seconds=max(primary.profile.rate_window_seconds,selected.profile.rate_window_seconds))
        # Keep platform admission and actor identity from the primary administrator configuration.
        return replace(primary,profile=profile,fingerprint=selected.fingerprint)

    def capabilities_for(self,work):
        return self.proactive_capabilities if work.proactive is not None and not getattr(work,'continuation',False) and self.dedicated_proactive() else self.capabilities

    @staticmethod
    def closing_output(profile):
        # Protect a full input and a usable reply while tool results are still unknown.
        # The final wire request can reclaim unused input capacity or fund a longer answer.
        return min(2048,profile.max_output_tokens) if profile.wire_profile=='openai-responses-v1' else profile.max_output_tokens

    def cost_status(self):
        result=self.usage.costs()
        result['engine']='agent' if self.agent else 'legacy'
        result['route_reason']='model_not_configured'
        result['next_route']='blocked'
        try:
            profile=self.config.snapshot().profile
            output=self.closing_output(profile) if self.agent else profile.max_output_tokens
            amount=(1 if self.agent else 2)*profile.reserve(profile.max_input_tokens,output)
            result['admission_micro']=str(amount*profile.price.reference_rate/1_000_000)
            try:
                self.usage.check_primary(day(self.usage.clock()),profile,amount)
                result.update(next_route='primary',route_reason='primary_budget_available')
            except ModelError as exc:
                result['route_reason']=str(exc)
                if str(exc)=='primary_budget_exceeded':
                    fallback=self.fallback.snapshot().profile
                    require(fallback.provider=='deepseek','fallback_configuration')
                    require(fallback.price.reference_unit==profile.price.reference_unit,'reference_unit_mismatch')
                    result['next_route']='fallback'
        except ModelError as exc:
            result['route_reason']=str(exc)
        result['primary']=self.config.status()
        try:
            fallback=self.fallback.snapshot().profile
            require(fallback.provider=='deepseek','fallback_configuration')
            if self.config.current:
                require(fallback.price.reference_unit==self.config.current.profile.price.reference_unit,'reference_unit_mismatch')
            result['fallback_ready']=True
        except ModelError as exc:
            result['fallback_ready']=False
            result['fallback_reason']=str(exc)
        result['fallback']=self.fallback.status()
        return result

    def record_route(self,work,reason):
        diagnostics=getattr(self.backend,'diagnostics',None)
        if diagnostics:
            diagnostics.span(uuid.uuid4().hex,work.request.request_id,'model_route',0,
                             self.backend.clock(),outcome=reason)

    def record_quota_denial(self, work, exc, bound, profile):
        if exc.budget_details:
            # Admitted proactive requests are already visible in the group event stream.
            self.backend.diagnostics.chat_event(work.request.request_id, 'control', self.backend.clock(),
                status='quota_denied', reason=str(exc), input_bound=bound, output_bound=profile.max_output_tokens,
                **dict(exc.budget_details))

    def is_chat(self,content):
        if self.agent is None or getattr(self.backend.settings,'chat_engine','legacy')!='agent': return False
        if replies.explicit_chat(content): return True
        command = replies.command_text(content)
        return bool(content.strip() and not command.startswith(('/', '／'))
                    and not replies.recognizes_message(command))

    def capture(self,work):
        try:
            work.model_snapshot=self.config.snapshot()
            if work.request.kind=='group':
                work.model_snapshot=work.model_snapshot.for_group(work.request.conversation_id)
            if work.model_snapshot.fingerprint:
                self.usage.configuration(work.model_snapshot.profile.config_version,work.model_snapshot.fingerprint)
            work.model_subject=work.model_snapshot.subject(work.request)
            if work.addressed_background or (work.chat and work.missing_anchor and work.request.kind=='group'):
                self.agent.proactive.capture_addressed_context(work)
        except ModelError as exc: work.model_error=str(exc)

    def use_fallback(self,work):
        require(not work.budget_fallback and work.model_attempts==0,'primary_budget_exceeded')
        self.record_route(work,'primary_budget_exceeded')
        try: fallback=self.fallback.snapshot()
        except ModelError: raise ModelError('fallback_not_configured') from None
        if work.request.kind=='group':fallback=fallback.for_group(work.request.conversation_id)
        require(fallback.profile.provider=='deepseek','fallback_configuration')
        require(fallback.profile.price.reference_unit==work.model_snapshot.profile.price.reference_unit,'reference_unit_mismatch')
        self.usage.configuration(fallback.profile.config_version,fallback.fingerprint)
        work.primary_model_snapshot=work.model_snapshot
        # Preserve the primary configuration's verified platform identity.
        work.model_snapshot=replace(work.model_snapshot,profile=fallback.profile,fingerprint=fallback.fingerprint)
        work.budget_fallback=True

    def route(self,work):
        if work.budget_fallback or work.proactive is not None and not getattr(work,'continuation',False):return
        profile=work.model_snapshot.profile
        # Agent holds the final response before admitting the actual first body.
        slots=1 if self.agent and work.chat and work.proactive is None else 2
        output=self.closing_output(profile) if slots==1 else profile.max_output_tokens
        amount=slots*profile.reserve(profile.max_input_tokens,output)
        try:
            self.usage.check_primary(day(self.usage.clock()),profile,amount,user=self.usage.key('user',work.model_subject))
            self.record_route(work,'primary_budget_available')
        except ModelError as exc:
            if str(exc)!='primary_budget_exceeded':raise
            self.record_quota_denial(work, exc, profile.max_input_tokens, replace(profile, max_output_tokens=output))
            self.use_fallback(work)

    def fallback_valid(self,work):
        if not work.budget_fallback:return True
        try:
            current=self.config.snapshot();fallback=self.fallback.snapshot()
            return (current.fingerprint==work.primary_model_snapshot.fingerprint
                and current.profile.config_version==work.primary_model_snapshot.profile.config_version
                and fallback.fingerprint==work.model_snapshot.fingerprint
                and fallback.profile.config_version==work.model_snapshot.profile.config_version)
        except (ModelError,OSError):return False

    async def routed(self,work,operation,deadline):
        self.route(work)
        try:return await operation(deadline)
        except ModelError as exc:
            # A competing request may reserve the budget during image/tool IO.
            # Only a pre-permit rejection may choose another model; never retry HTTP.
            if str(exc)!='primary_budget_exceeded' or work.model_attempts or work.budget_fallback or work.proactive is not None and not getattr(work,'continuation',False):raise
            self.use_fallback(work)
            work.image_bytes=0
            return await operation(deadline)

    def start(self):
        async def prices():
            while True:
                await self.config.refresh_price(self.client)
                if self.dedicated_proactive():await self.proactive_config.refresh_price(self.client)
                await asyncio.sleep(3600)
        self.task=asyncio.create_task(prices())

    def request_stop(self):
        self.stopping=True
        if self.task: self.task.cancel()
        self.admin.request_stop()

    async def quiesce(self):
        self.request_stop()
        if self.task:
            await asyncio.gather(self.task,return_exceptions=True)
        await self.admin.quiesce()

    async def close(self):
        await self.quiesce()
        await self.admin.close()
        if self.agent: self.agent.close()
        self.usage.close()

    def check(self,work,deadline,leases=()):
        require(self.fallback_valid(work),'fallback_configuration_changed')
        if getattr(work,'chat',False):
            require(getattr(self.backend.settings,'chat_engine','legacy')=='agent','policy_denied')
            require(self.agent.story_valid(work.story_versions),'story_revoked')
            require(self.agent.memory_valid(work),'chat_memory_deleted')
            require(self.agent.images_valid(work),'image_not_available')
            require(self.agent.entity_valid(work),'query_source_changed')
            require(self.agent.web_valid(work),'chat_capability_revoked')
            require(self.agent.proactive.valid(work),'proactive_stale')
        check_query_work(self.backend,work,deadline,leases)

    async def current_repository(self):
        return await QueryRuntime(self.backend).current_repository()

    async def followup(self,work,context,operation):
        return await QueryRuntime(self.backend).followup(work,context,operation,
                                                        validate=self.check,failure=failure)

    async def prepare_chat(self,work,content):
        question = replies.chat_command(content)
        if question is None:
            question = content.strip()
        try:
            if work.request.image_issue or work.chat_addition_image_error:
                return failure(work.request.image_error or work.chat_addition_image_error)
            require(bool(question or work.request.attachments or work.request.quoted_text
                         or work.request.quote_hint or work.missing_anchor),'invalid_argument')
            question=question or ('[图片]' if work.request.attachments else '[引用消息]')
            require(work.request.policy.natural_query=='model','policy_denied')
            if work.model_error: raise ModelError(work.model_error)
            require(work.model_snapshot is not None and (work.model_subject is not None or work.proactive is not None),'model_not_configured')
            require(not work.native_claimed,'multiple_ai_requests')
            work.native_claimed=True
            if work.proactive is not None and not getattr(work,'continuation',False):
                user=self.usage.key('service',work.request.instance_id,work.request.app_id,work.request.conversation_id,
                    work.service_policy.service_subject_id,'proactive')
            else:user=self.usage.key('user',work.model_subject)
            group=self.usage.key('group',work.request.conversation_id) if work.request.kind=='group' else None
            async def operation(deadline):
                # A reviewed replacement may close the work just after it receives a slot.
                if work.proactive is not None:
                    require(work.active,'proactive_stale')
                work.model_started_at=time.monotonic()
                local_activity, local_ranking = self.agent.standalone_facts(work, question)
                if local_activity is not None or local_ranking is not None:
                    return await self.agent.run(work, question, user, group, deadline,
                                                local_activity=local_activity, local_ranking=local_ranking)
                return await self.routed(work,lambda end:self.agent.run(work,question,user,group,end),deadline)
            execution_seconds, _ = self.agent.turn_timing(work)
            seconds=min(execution_seconds,work.content_deadline-time.monotonic(),
                        work.request.timestamp_ms/1000+298-self.backend.clock()-5)
            expires_at = work.content_deadline if work.proactive is not None else None
            if expires_at is not None:
                require(time.monotonic() < expires_at, 'candidate_expired')
            require(seconds>0,'execution_timeout')
            wait = not work.chat_pilot or work.proactive is None or work.continuation
            return await self.backend.models.run(user,operation,execution_seconds=seconds,expires_at=expires_at,
                                                 deadline=work.send_deadline,wait=wait)
        except (ModelError,ProtocolError,KnowledgeError,asyncio.TimeoutError) as exc:
            code=('execution_timeout' if isinstance(exc,asyncio.TimeoutError) else
                  exc.code if isinstance(exc,ProtocolError) else str(exc))
            if (work.chat_pilot and work.proactive is not None and not work.continuation
                    and code=='model_queue_busy' and self.agent.proactive.valid(work)):
                self.agent.proactive.trace(work,'control',status='proactive_busy',reason=code,source='scheduler')
                self.agent.proactive.decision(work,'{"participation":"skip"}')
                return replies.PreparedReply('',business_status='proactive_skip')
            if code=='execution_timeout' and work.send_deadline is not None:
                self.agent.proactive.trace(work,'control',stage=work.model_stage,status='continuation_expired')
            self.agent.proactive.trace(work,'error',status=code,model_attempts=work.model_attempts,stage=work.model_stage)
            if work.proactive is not None and code == 'candidate_expired':
                self.backend.finish(work, 'expired', reason=code)
            else:
                self.agent.audit(self.agent.store.finish,work.delivery,code)
            return replies.PreparedReply('',business_status='proactive_error') if work.proactive is not None else failure(code)

    def proactive_charge_check(self,work,billing_request_id,*,replacing_attempt=None):
        if (work.proactive is None or getattr(work,'continuation',False)
                or billing_request_id!=work.service_request_id):
            return None
        policy=work.service_policy
        if replacing_attempt is not None and not uses_proactive_day_accounting(policy):
            return None
        def check(at,amount):
            return self.agent.service_budget.check(policy,'proactive',work.model_snapshot.profile,billing_request_id,
                amount,at=at,replacing_attempt=replacing_attempt,
                reply_times=self.agent.store.proactive_replies(work.request.scope) if replacing_attempt is None else (),
                **(self.agent.proactive.opportunity_budget(work) if replacing_attempt is None else {}))
        return check

    def proactive_charge_denied(self,work,exc):
        data=dict(exc.budget_details)
        self.agent.proactive.control_event(work.request,str(exc),**data)
        raise ModelError('quota_exceeded' if str(exc) in ('chat_service_call_limit','chat_service_cost_limit',
            'chat_service_daily_cost_limit','chat_service_pacing_limit',
            'chat_opportunity_call_limit','chat_opportunity_cost_limit') else str(exc)) from None

    def reserve(self,work,attempt,user,group,bound,*,billing_request_id=None,action_budget=(),lightweight_stage=None,
                max_output_tokens=None):
        profile=work.model_snapshot.profile
        if lightweight_stage is not None:
            require(work.proactive is not None and work.proactive.lightweight and not action_budget,'invalid_reservation')
            one_pass=work.request.conversation_id in self.agent.proactive.one_pass_groups
            profile=lightweight_profile(profile,lightweight_stage or one_pass)
            require(bound==profile.max_input_tokens,'invalid_reservation')
        elif max_output_tokens is not None:
            require(type(max_output_tokens) is int and 64<=max_output_tokens<=profile.max_output_tokens,'invalid_reservation')
            profile=replace(profile,max_output_tokens=max_output_tokens)
        billing_request_id=billing_request_id or work.service_request_id or work.request.request_id
        if getattr(work,'continuation',False):
            self.agent.proactive.check_continuation_budget(work,profile.reserve(bound,profile.max_output_tokens)*profile.price.reference_rate/1_000_000+sum(count*rate for _,count,rate in action_budget))
        try:
            self.usage.reserve(billing_request_id,attempt,user,group,profile,bound,action_budget=action_budget,
                               admit=self.proactive_charge_check(work,billing_request_id))
        except ServiceError as exc:
            self.proactive_charge_denied(work,exc)
        except ModelError as exc:
            self.record_quota_denial(work, exc, bound, profile)
            raise
        if lightweight_stage is not None:
            self.backend.diagnostics.chat_event(work.request.request_id,'attempt_stage',self.backend.clock(),
                attempt_id=attempt,stage='generation' if lightweight_stage else 'decision')

    def _image_tokens(self,work,messages):
        image_count=sum(len(message.get('images',())) for message in messages)
        if not image_count:
            return 0
        vision=self.capabilities_for(work).vision(work.model_snapshot)
        require(vision is not None,'image_capability_unverified')
        require(image_count<=3 and all(message.get('image_detail')==vision.detail for message in messages if message.get('images')),
                'image_count_exceeded')
        return image_count*vision.max_image_tokens

    def input_bound(self,work,messages,tools,*,body=None):
        from ..sources.model_provider import request_body as bound_body
        profile=work.model_snapshot.profile
        image_tokens=self._image_tokens(work,messages)
        if body is None and image_tokens:
            # Fit optional tools against the same text and image parts used at dispatch.
            body=bound_body(profile,messages,tools,include_image_data=False)
        elif body is None:
            body=bound_body(profile,[{key:value for key,value in message.items() if key not in ('images','image_detail')} for message in messages],tools)
        elif image_tokens:
            # Keep the final schema and tool choices. Only image data has a separate token bound.
            body = _without_image_urls(body)
        return _text_bound(body) + image_tokens

    def lightweight_request(self,work,messages,generation,*,check_bound=True):
        one_pass=work.request.conversation_id in self.agent.proactive.one_pass_groups
        profile=lightweight_profile(work.model_snapshot.profile,generation or one_pass)
        require(all(m['role'] in ('system','user','assistant')
                    and set(m)=={'role','content'} and isinstance(m['content'],str) for m in messages),
                'model_protocol_error')
        body=request_body(profile,messages,[])
        if not generation:
            body['text']={'format':self.agent.proactive.response_format(one_pass=one_pass, text_last=one_pass)}
        bound=self.input_bound(work,messages,[],body=body)
        if check_bound:
            require(bound<=profile.max_input_tokens,'model_input_too_large')
        return profile,body,bound

    def trace_provider_chat(self, work, attempt, profile, body, bound, light, web, recorded, image_tokens):
        proactive = work.proactive
        schema = body.get('text', {}).get('format', {}).get('name')
        if web is not None:
            entry, stage = 'public_search', 'lookup'
        else:
            if light:
                entry = 'lightweight'
            elif schema == 'proactive_one_pass':
                entry = 'proactive_image'
            elif work.continuation or getattr(proactive, 'followup', None) is not None:
                entry = 'continuation'
            else:
                entry = 'proactive' if proactive is not None else 'addressed'
            if schema == 'proactive_participation':
                stage = 'decision'
            elif schema == 'proactive_one_pass' or (
                    proactive is not None and not getattr(work, 'proactive_generation', False) and schema is None):
                stage = 'decision_and_generation'
            else:
                stage = 'tools_available' if body.get('tools') else 'generation'
        observation = {}
        try:
            shadow = shadow_input_bound(_without_image_urls(body) if image_tokens else body, image_tokens)
            if type(shadow) is int and 1 <= shadow <= 10**6:
                observation['shadow_input_bound'] = shadow
                if recorded is not None and recorded['state'] == 'settled':
                    actual = json.loads(recorded['usage']).get('input_total')
                    if type(actual) is int and 0 <= actual <= 10**6:
                        observation.update(actual_input_tokens=actual, shadow_underestimated=shadow < actual)
            else:
                logger.warning('Invalid shadow input estimate')
        except Exception:
            # This runs in finally. An optional estimate must never replace a result or transport error.
            logger.warning('Shadow input estimate unavailable')
        self.backend.diagnostics.chat_event(work.request.request_id, 'provider_chat', self.backend.clock(),
            attempt_id=attempt, trigger=work.request.trigger, entry=entry, stage=stage,
            transport='native',
            persona_reason=work.persona_reason if web is None else 'not_used',
            persona_version=(None if web is not None else work.persona_version.rsplit('/', 1)[-1]
                             if work.persona_reason == 'approved' else work.persona_version),
            template_version=CHAT_TEMPLATE_VERSION, provider=profile.provider, wire_profile=profile.wire_profile,
            model=body['model'], profile_version=profile.config_version,
            reasoning_effort=body.get('reasoning', {}).get('effort', body.get('reasoning_effort')),
            output_limit=next(body[key] for key in ('max_output_tokens', 'max_completion_tokens', 'max_tokens')
                              if key in body),
            input_bound=bound, input_limit=profile.max_input_tokens, **observation,
            context=provider_chat_context(body, work), cuts=sorted(work.chat_context_cuts) if web is None else [])

    async def attempt(self,work,messages,tools,user,group,deadline,leases=(),*,require_tool=False,reservation=None,
                      web=None,billing_request_id=None,service_policy=None,summary_source_ids=(),visual_one_pass=False,
                      max_output_tokens=None,parallel_tool_calls=False):
        profile=work.model_snapshot.profile
        light=work.proactive is not None and getattr(work.proactive,'lightweight',False)
        self.check(work,deadline,leases)
        if service_policy is not None:require(self.agent.services.policy(work.model_snapshot,work.request.conversation_id)==service_policy,'chat_service_revoked')
        flexible=(getattr(work,'chat',False) and work.proactive is None and service_policy is None
                  and billing_request_id is None and max_output_tokens is None
                  and profile.wire_profile=='openai-responses-v1')
        charge_id = billing_request_id or work.service_request_id or work.request.request_id
        if reservation is not None:
            require(web is None, 'invalid_reservation')
            held_input, held_output = self.usage.reply_limits(reservation, charge_id, user, group, profile)
            if not flexible and not light:
                # A spare decision hold can fund compaction, but not a full generation.
                require(max_output_tokens is None or type(max_output_tokens) is int and max_output_tokens == held_output,
                        'invalid_reservation')
                max_output_tokens = held_output
        if flexible and require_tool and len(tools)==1 and tools[0]['function']['name']=='web_search':
            max_output_tokens=min(1024,profile.max_output_tokens)
        if light:
            require(reservation is not None and not tools and not require_tool and web is None
                    and billing_request_id is None and service_policy is None,'invalid_reservation')
            profile,body,bound=self.lightweight_request(work,messages,getattr(work,'proactive_generation',False))
        else:
            if max_output_tokens is not None:
                require(type(max_output_tokens) is int and 64<=max_output_tokens<=profile.max_output_tokens,'invalid_reservation')
                profile=replace(profile,max_output_tokens=max_output_tokens)
            body=request_body(profile,messages,tools,parallel_tool_calls=parallel_tool_calls)
        if (not light and work.proactive is not None and web is None and service_policy is None
                and billing_request_id is None and not getattr(work,'proactive_generation',False) and profile.wire_profile=='openai-responses-v1'):
            body['text']={'format':self.agent.proactive.response_format(one_pass=visual_one_pass, lookup=
                self.agent.proactive.uses_public_lookup(work.request.conversation_id, getattr(work.proactive,'evidence_route','')))}
        action_budget=()
        if web is not None:
            require(profile.wire_profile=='openai-responses-v1' and not tools,'chat_capability_unverified')
            web_calls = 1 if self.agent.proactive.uses_public_lookup(
                work.request.conversation_id, getattr(work.proactive, 'evidence_route', '')) else web.max_calls
            body.update(tools=[{'type':'web_search','search_context_size':'low'}],max_tool_calls=web_calls)
            action_budget=(('web_search',web_calls,web.unit_cost_micro),)
        # Verified native wires support required tool choice; no fallback/retry.
        if require_tool and tools and (profile.provider=='deepseek' and profile.reasoning_effort in (None,'none') or profile.wire_profile=='openai-responses-v1'):
            body['tool_choice']='required'
        # Registered text-only byte-BPE profiles: serialized UTF-8 bytes plus
        # 4096 tokens for bounded wire framing is a conservative input ceiling.
        image_tokens = 0
        if not light:
            bound=self.input_bound(work,messages,tools,body=body)
            if bound > profile.max_input_tokens and getattr(work, 'proactive_generation', False):
                self.agent.record_input_overflow(work, messages, tools, bound)
            require(bound<=profile.max_input_tokens,'model_input_too_large')
            image_tokens=self._image_tokens(work,messages)
            if web is not None:
                # Hosted search adds billable context after transmission. Keep
                # the wire check above and reserve the profile's full input
                # allowance, then settle with the provider's reported usage.
                bound=profile.max_input_tokens
        attempt=reservation if reservation is not None else uuid.uuid4().hex
        if reservation is None:
            try:
                self.reserve(work,attempt,user,group,bound,billing_request_id=charge_id,action_budget=action_budget,
                             max_output_tokens=profile.max_output_tokens)
            except ModelError as exc:
                # Only a pre-admission denial can narrow the output. Hosted context and
                # all allowed search fees remain reserved, including on unknown usage.
                limit=self.closing_output(profile)
                if (not flexible or limit>=profile.max_output_tokens
                        or str(exc) not in ('quota_exceeded','primary_budget_exceeded')):raise
                profile=replace(profile,max_output_tokens=limit)
                self.reserve(work,attempt,user,group,bound,billing_request_id=charge_id,action_budget=action_budget,
                             max_output_tokens=profile.max_output_tokens)
                body['max_output_tokens']=limit
        elif flexible:
            require(not tools, 'invalid_reservation')
            limit=self.usage.fit_reply(attempt,profile,bound)
            profile=replace(profile,max_output_tokens=limit)
            body['max_output_tokens']=limit
        else:
            require(bound <= held_input and profile.max_output_tokens == held_output
                    and (not light or held_input == profile.max_input_tokens), 'invalid_reservation')
        started=False;began=time.monotonic();kind='generation' if not tools else 'routing';transport={}
        work.model_stage=('generation' if getattr(work,'proactive_generation',False)
                          else 'decision' if work.proactive is not None else 'model')
        marks = {}
        def validate_dispatch():
            self.check(work,deadline,leases)
            output_key = ('max_output_tokens' if profile.wire_profile == 'openai-responses-v1'
                          else 'max_completion_tokens' if profile.provider == 'openai' else 'max_tokens')
            require(type(body.get(output_key)) is int and body[output_key] == profile.max_output_tokens
                    and body.get('max_tool_calls') == (web_calls if web is not None else None),
                    'invalid_reservation')
            if summary_source_ids:
                sources=self.agent.store.read(work.request.scope,summary_source_ids)['messages']
                require(len(sources)==len(summary_source_ids),'chat_memory_deleted')
            if service_policy is not None:require(self.agent.services.policy(work.model_snapshot,work.request.conversation_id)==service_policy,'chat_service_revoked')

        async def dispatch():
            nonlocal started
            validate_dispatch()
            marks['permit_wait'] = time.monotonic()
            permitted_until=await self.backend.permissions.acquire(work,deadline,attempt_id=attempt)
            marks['permit_granted'] = time.monotonic()
            validate_dispatch()
            require(time.monotonic()<permitted_until,'permission_expired')
            try:
                self.usage.start(attempt,profile,admit_rollover=self.proactive_charge_check(
                    work,charge_id,replacing_attempt=attempt))
            except ServiceError as exc:
                self.proactive_charge_denied(work,exc)
            except ModelError as exc:
                self.record_quota_denial(work, exc, bound, profile)
                raise
            started=True
            # No await/queue/tool work between the consumed permit and this HTTP.
            async def send():
                remaining=max(.001, deadline-time.monotonic())
                marks['http_start'] = time.monotonic()
                try:
                    return await asyncio.wait_for(self.client.request(profile,body,timeout=remaining,transport=transport),remaining)
                finally:
                    marks['http_done'] = time.monotonic()
            result=await send()
            if (getattr(work,'chat',False) and work.proactive is None and work.request.kind=='group'
                    and result.error_code=='provider_unavailable' and transport.get('tls_failed_before_send')
                    and not work.named_tls_retried and time.monotonic()<deadline
                    and work.model_attempts < min(8,work.model_attempt_limit)):
                if work.model_attempts+1 == min(8,work.model_attempt_limit):
                    # Preserve the final answer slot without bypassing mandatory lookup.
                    if require_tool or web is not None:
                        return result
                    if tools:
                        for key in ('tools','tool_choice','parallel_tool_calls'):
                            body.pop(key,None)
                work.named_tls_retried=True
                # The gateway consumes each permission nonce once. The failed
                # handshake sent no provider request, so keep the usage reservation.
                validate_dispatch()
                retry_until=await self.backend.permissions.acquire(work,deadline)
                validate_dispatch()
                require(time.monotonic()<retry_until,'permission_expired')
                first_failure=transport['elapsed_ms']
                transport.clear()
                try:
                    result=await send()
                finally:
                    if transport:transport['first_tls_failure_ms']=first_failure
            return result
        try:
            result=await dispatch()
            if result.transport_error and work.proactive is not None:
                self.agent.proactive.trace(work,'error',status='provider_unavailable',name=result.transport_error)
            actions=result.provider_actions or ((ProviderAction('web_search',None),) if web is not None else ())
            self.usage.settle(attempt,result.usage,result.error_code,actions=actions)
            if result.status=='ok':
                require(type(result.native_calls) is int and 0<=result.native_calls<=(web_calls if web else 0)
                        and all(action.count==0 or web is not None and action.count is not None and action.count<=web_calls
                                for action in result.provider_actions),'provider_action_budget_exceeded')
            # Settle the external charge first; revoked/deleted inputs cannot
            # authorize saving the returned visible text in the audit log.
            self.check(work,deadline,leases)
            if getattr(work,'chat',False) and service_policy is None:
                self.agent.audit(self.agent.store.event,work.delivery,'model/'+attempt,'model',
                    {'attempt_id':attempt,'status':result.status,'error_code':result.error_code,
                     'usage_status':result.usage.status,'transport_error':result.transport_error,'visible':result.text or '',
                     'native_calls':result.native_calls,'provider_actions':[dict(kind=action.kind,count=action.count) for action in result.provider_actions],
                     'input_total':result.usage.input_total,'output_total':result.usage.output_total,
                     'elapsed_ms':int((time.monotonic()-began)*1000)})
            if result.tool_calls:
                name=result.tool_calls[0].name
                kind=name if name in TOOLS or getattr(work,'chat',False) and name in ('web_search','story_search','story_read','guide_search','guide_read','group_memory_search','group_memory_read','image_read','research_task','read_entity_fields','song_analysis','activity_schedule','calculate','knowledge_read') else 'unrecognized_tool'
            elif tools: kind='routing_text' if result.status=='ok' else 'routing'
            self.check(work,deadline,leases)
            if service_policy is not None:require(self.agent.services.policy(work.model_snapshot,work.request.conversation_id)==service_policy,'chat_service_revoked')
            require(result.status=='ok',result.error_code or 'model_protocol_error')
            return result
        except BaseException as exc:
            code=exc.code if isinstance(exc,ProtocolError) else str(exc) if isinstance(exc,(ModelError,KnowledgeError)) else 'attempt_interrupted'
            if not started: self.usage.release(attempt,code)
            elif self.usage.get(attempt)['state']=='started':
                self.usage.settle(attempt,Usage(),code,actions=(ProviderAction('web_search',None),) if web is not None else ())
            raise
        finally:
            if work.proactive is not None or (work.chat_pilot and service_policy is None):
                marks['attempt_done'] = time.monotonic()
                offsets = {key+'_ms': min(3600000, max(0, round((stamp-began)*1000)))
                           for key, stamp in marks.items()}
                lane = ('named' if work.proactive is None else 'continuation' if work.continuation
                        else 'evidence' if getattr(work.proactive,'evidence_route','') else 'ordinary')
                self.backend.diagnostics.chat_event(work.request.request_id, 'attempt_timing', self.backend.clock(),
                    attempt_id=attempt, lane=lane, **offsets)
            if transport:
                data={**transport,'attempt_id':attempt,'model_stage':work.model_stage,
                      'input_images':sum(len(message.get('images',())) for message in messages)}
                # Validate the same allowlist before either sink sees provider metadata.
                try:payload=self.backend.diagnostics.chat_metadata('transport',data)
                except ValueError:
                    logger.warning('Model transport metadata rejected request=%s',work.request.request_id)
                else:
                    logger.info('Model transport request=%s data=%s',work.request.request_id,payload)
                    self.backend.diagnostics.chat_event(work.request.request_id,'transport',self.backend.clock(),**data)
            recorded = None
            if getattr(work,'chat',False) and service_policy is None:
                recorded=self.usage.get(attempt)
                self.agent.audit(self.agent.store.event,work.delivery,'model/'+attempt,'model',
                    {'attempt_id':attempt,'state':recorded['state'],'error_code':recorded['error_code'],
                     'billing_incomplete':bool(recorded['billing_incomplete']),
                     'elapsed_ms':int((time.monotonic()-began)*1000)})
            self.usage.observe(attempt,kind,min(3600000,int((time.monotonic()-began)*1000)))
            if 'http_start' in marks and getattr(work, 'persona_reason', None) is not None and service_policy is None:
                self.trace_provider_chat(work, attempt, profile, body, bound, light, web, recorded, image_tokens)
            body.clear()  # No prompt/response state retained by the runtime owner.

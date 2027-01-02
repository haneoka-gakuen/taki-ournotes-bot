// L3: Read-only complete-ledger costs, budget routing explanations and execution facts; no model calls.
import { h } from './runtime.js';
import { button, stamp } from './views.js';
const number=v=>{if(v==null)return '未知';const [a,b=1]=String(v).split('/').map(Number);return Number.isFinite(a/b)?(a/b).toLocaleString('zh-CN',{maximumFractionDigits:6}):'未知';};
export const money=v=>v==null?'未知':numberFraction(v,1e6);
function numberFraction(v,d){const [a,b=1]=String(v).split('/').map(Number);return number(a/b/d);}
const reasons={primary_budget_available:'主模型余额通过初步检查，首轮按请求另行核算',primary_budget_exceeded:'主模型余额不足以覆盖安全预留',fallback_not_configured:'备用模型尚未配置',model_not_configured:'模型尚未配置',fallback_configuration:'备用模型配置不符合要求',reference_unit_mismatch:'主备计价单位不一致',primary_budget_currency:'主模型预算需要美元计价',usage_unavailable:'存在无法确定上限的用量，已暂停模型准入'};
const reason=v=>reasons[v]||v||'原因未采集';
const data=s=>s.overview.value?.backend?.sections?.service;
export function costAlerts(s){
 const section=data(s),c=section?.data?.model_costs,u=section?.data?.weighted_usage;
 const alerts=[];
 if(!c)alerts.push('费用状态尚未采集');
 if(section?.stale||s.stale.value)alerts.push('连接或采集状态异常，以下费用可能已陈旧');
 if(c?.next_route==='blocked')alerts.push('模型准入受阻：'+reason(c.route_reason));
 if(c&&c.fallback_ready!==true)alerts.push('备用模型未就绪：'+reason(c.fallback_reason)+'；主模型预算不足时无法继续服务');
 if(u?.billing_incomplete)alerts.push(`${u.billing_incomplete} 条用量未完整结算，相关预留继续保留`);
 if(c?.next_route==='fallback')alerts.push('点名预计使用 DeepSeek：'+reason(c.route_reason));
 return h('section',[h('h2','模型费用提醒'),...alerts.map(t=>h('p',{role:'status'},t)),!alerts.length&&h('p','当前未发现模型费用或准入异常'),h('small','配置就绪不代表服务商连通已验证；实际调用仍受群权限、个人额度与并发限制。')]);
}
const usd=value=>value==null?'未知':'USD '+money(value);
const route=value=>({primary:'主模型',fallback:'DeepSeek 备用',blocked:'暂停准入'})[value]||'尚未采集';
const stats=items=>h('dl',{class:'budget-stats'},items.map(([label,value])=>h('div',[h('dt',label),h('dd',value)])));

export function dailyCostSummary(s){
 const section=data(s),c=section?.data?.model_costs,u=section?.data?.weighted_usage;
 const totals=c&&u?.day===c.day?Object.entries(u.reference_cost_micro||{}):[];
 return h('section',{class:'dashboard-card'},[
   h('div',{class:'card-heading'},[h('h2','今日费用与预算'),button('查看费用',()=>s.navigate('costs'))]),
   c?h('div',[
     h('p',{class:'field-note'},[c.day,' · 北京时间',section.stale?' · 数据陈旧':'']),
     h('div',{class:'metric-focus'},[h('small','已发生参考费用'),h('strong',totals.length?totals.map(([currency,value])=>currency+' '+money(value)).join(' · '):c.items?.length?'尚未采集':'暂无记录')]),
     stats([['主模型每日上限',usd(c.limit_micro)],['主模型预算余量',usd(c.remaining_micro)]]),
     h('small','参考费用按登记价格估算。预算余量已扣除适用的费用和预留。'),
   ]):h('p','费用尚未采集。'),
 ]);
}
export function proactiveBudgetObservation(s,{compact=false,collapsed=false}={}){
 const settings=s.chatSettings.value;
 const event=settings?.group_id===s.groupId.value&&settings.recent_events?.find(e=>e.data?.day_paced_available_micro!=null&&e.data.risk_limit_micro==null);
 if(!event)return h('div',{class:'proactive-budget-observation'},[
   h('strong','日内可用额度'),h('p',{class:'field-note'},s.chatReadError.value?'预算记录读取失败。':'近期没有日预算检查记录。'),
 ]);
 const value=event.data;
 const details=()=>[
   stats([['日上限',usd(value.day_limit_micro)],['已确认费用',usd(value.day_known_micro)],['当日待核',usd(value.day_unknown_micro)],['在途预留',usd(value.day_reserved_micro)]]),
   h('p',{class:'field-note'},'显示该次预算检查时已开放的可用额度。已结束的待核费用归原计费日，跨日仍在途的请求继续占用额度。'),
 ];
 return h('div',{class:'proactive-budget-observation'},[
   h('div',{class:'proactive-budget-heading'},[h('strong','日内可用额度'),h('span',{class:'state-pill'},'检查时记录')]),
   h('strong',{class:'proactive-budget-value'},usd(value.day_paced_available_micro)),
   h('small',stamp(event.observed_at)+(s.chatReadError.value?' · 读取失败，保留上次数据':'')),
   !compact&&(collapsed?h('details',[h('summary','日预算占用明细'),...details()]):h('div',details())),
 ]);
}
export function costsView(s){
 const section=data(s),c=section?.data?.model_costs;
 const columns=['模型 / 币种','已发生参考费用','进行中预留','待核定预留','尝试 / 不完整'];
 return h('div',{class:'costs-page'},[
   h('div',{class:'page-heading'},[h('div',[h('h1','费用与预算'),h('p',{class:'page-intro'},'查看今日模型账本、准入预算和各类预留。')]),button('刷新费用',()=>s.load(s.overview,'overview'))]),
   !c?h('section',[h('p','费用尚未取得，请等待总览刷新。')]):h('div',[
     h('section',[h('h2','主模型准入预算'),h('small',c.day+' · 北京时间 00:00 重置 · 采集于 '+stamp(s.overview.value?.backend?.generated_at)),
       stats([['每日配置上限',usd(c.limit_micro)],['已用与预留合计',usd(c.primary_spent_and_reserved_micro)],['当前预算余量',usd(c.remaining_micro)]]),
       ...Object.entries(c.pools||{}).map(([key,p])=>h('div',[
         h('h3',key==='addressed'?'点名与用户查询':'主动接话与群摘要'),
         stats([['每日上限',usd(p.limit_micro)],['已用与预留',usd(p.used_micro)],['可用余额',usd(p.remaining_micro)]]),
         h('p',`已发生 ${usd(p.cost_micro)} · 进行中 ${usd(p.pending_micro)} · 待核定 ${usd(p.unknown_micro)}`),
       ])),
       h('p',['点名预计：',h('strong',route(c.next_route)),' · ',reason(c.route_reason)]),
       h('small','准入初检金额 '+usd(c.admission_micro)+'。在途请求保留原模型。备用模型及豁免调用的费用仍计入下方账本。'),
     ]),
     budgetEditor(s),
     h('section',[h('h2','今日费用账本'),
       h('details',{class:'technical'},[h('summary','费用和预留如何计算'),h('dl',{class:'cost-definitions'},[
         ['已发生参考费用','按已取得的用量与登记价格计算。服务商账单需另行核对。'],
         ['进行中预留','给待调用或在途请求占用的额度，结算或释放后更新。'],
         ['待核定预留','用量缺失或不完整时继续保留的额度，未计入已发生费用。'],
       ].map(([term,description])=>h('div',[h('dt',term),h('dd',description)])))]),
       c.items?.length?h('div',{class:'cost-table-scroll'},[
         h('table',{class:'cost-table'},[
           h('caption','按实际模型与币种分组'),
           h('thead',[h('tr',columns.map(label=>h('th',{scope:'col'},label)))]),
           h('tbody',c.items.map(i=>h('tr',[
             h('th',{scope:'row'},[i.provider+' / '+i.model,h('small',i.currency)]),
             ...[money(i.cost),money(i.pending),money(i.unknown),i.attempts+' / '+i.incomplete].map((value,index)=>
               h('td',[h('span',{class:'mobile-cell-label','aria-hidden':'true'},columns[index+1]),value])),
           ]))),
         ]),
       ]):h('p','今日暂无模型尝试。'),
     ]),
   ]),
   !c&&budgetEditor(s),
   h('section',[h('div',{class:'card-heading'},[h('h2','主动接话日预算'),button('查看群预算',s.navigateGroup)]),
     s.groupId.value?proactiveBudgetObservation(s):h('p','从群管理选择一个群，查看该群最近一次预算检查的日内额度。'),
   ]),
 ]);
}

function turnEditor(s,edit,model){
 const fields=(name,p)=>{
   const named=name==='named',title=named?'群内点名':'主动接话',saved=model.primary_budget.turn_limits?.[name];
   const field=(key,label,min,max)=>h('label',[
     label+'（'+min+'–'+max+'）',h('input',{type:'number',min,max,step:1,required:true,
       'aria-label':title+label,value:p[key],disabled:s.busy.value,
       onInput:e=>{p[key]=e.target.valueAsNumber;edit.dirty=true;}})]);
   const webMax=Math.max(0,p.model_calls-2),finalMax=Math.min(40,Math.floor(p.execution_seconds/2));
   return h('div',{key:name},[
     h('h3',title),
     h('p',Number.isInteger(p.execution_seconds)&&Number.isInteger(p.final_seconds)&&p.execution_seconds>p.final_seconds?
       `最多分析 ${p.execution_seconds-p.final_seconds} 秒，留 ${p.final_seconds} 秒回答。`:'请核对总时间和收尾时间。'),
     h('div',{class:'form-grid'},[
       field('model_calls','模型调用次数',2,named?8:6),field('tool_calls','工具操作次数',1,named?12:8),
       field('execution_seconds','总时间（秒）',20,named?150:60),
       field('final_seconds','收尾时间（秒）',5,Number.isFinite(finalMax)?finalMax:40),
       field('web_rounds','联网轮数',0,Number.isFinite(webMax)?webMax:0),
     ]),
     p.web_rounds>webMax&&h('p',{role:'alert'},'请减少联网轮数，给发起检索和最终回答各留一次模型调用。'),
     p.final_seconds>finalMax&&h('p',{role:'alert'},'收尾时间最多占总时间的一半，最长 40 秒。'),
     saved&&h('p',`已保存 · 模型 ${saved.model_calls} 次 · 工具 ${saved.tool_calls} 次 · 联网 ${saved.web_rounds} 轮 · 总计 ${saved.execution_seconds} 秒，含收尾 ${saved.final_seconds} 秒`),

   ]);
 };
 const p=model.profile,w=model.web_search;
 return h('details',{class:'technical'},[
   h('summary','单轮模型、工具与时间上限'),
   h('p','简单问题可以直接回答。查资料也会用掉模型次数，最后一次留给回答。联网轮数设为 0 可关闭本模式的网页检索。'),
   ...Object.entries(edit.limits).map(([name,p])=>fields(name,p)),
   h('p','主动初判和生成共用次数。每小时请求、回复和冷却时间在群管理中调整，替换候选不会重置本次机会。点名设置不影响私聊和直接查询。'),
   h('details',[h('summary','查看模型能力与其他限制'),
     h('p',model.code==='ready'&&p?`主模型 ${p.model} · 输入上限 ${p.max_input_tokens} Token · 输出上限 ${p.max_output_tokens} Token · 推理强度 ${p.reasoning_effort||'模型默认'}`:'主模型配置尚未就绪。'),
     h('p',w?.enabled?`主模型每轮联网最多调用搜索服务 ${w.max_calls} 次。`:'主模型联网未启用或未获批准。'),
     h('p','在「模型配置」分别调整主模型和主动模型的输入、输出、推理与联网设置。推理可能占用输出额度。单轮设置不能授予联网权限。'),
   ]),
 ]);
}

export function budgetEditor(s){
 const model=s.budgetModel.value,budget=model?.primary_budget,edit=s.budgetEdit.value;
 const conflict=edit?.dirty&&budget&&JSON.stringify(edit.guard)!==JSON.stringify(budget.guard);
 return h('section',{class:'budget-editor'},[
   h('h2','编辑每日主模型上限'),
   !budget||!edit?h('div',[h('p','每日预算设置尚未取得。'),button('读取预算设置',s.refreshBudget,s.busy.value)]):h('div',[
     h('p','当前生效：'+'USD '+budget.daily_usd),
     h('label',['每日上限（美元）',h('input',{type:'text',inputmode:'decimal','aria-label':'每日主模型预算（美元）',value:edit.daily,disabled:s.busy.value,
       onInput:e=>{edit.daily=e.target.value;edit.dirty=true;}})]),
     budget.proactive_percent!=null&&h('div',[
       h('label',['每日主动占比（%）',h('input',{type:'number',min:0,max:100,step:0.1,value:edit.percent,disabled:s.busy.value,
         onInput:e=>{edit.percent=e.target.valueAsNumber;edit.dirty=true;}})]),
       Number.isInteger(edit.percent*10)&&edit.percent>=0&&edit.percent<=100&&/^\d{1,6}(?:\.\d{1,6})?$/.test(edit.daily)&&(()=>{
         const total=Math.round(Number(edit.daily)*1e6),active=Math.floor(total*(edit.percent*10)/1000);
         return h('p',`点名 ${(1000-edit.percent*10)/10}% · ${usd(total-active)}　主动 ${edit.percent}% · ${usd(active)}`);
       })(),
       h('p','每日比例适用于主模型金额和群每日额度。两边互不借用，调整后保留今天的用量。'),
       h('details',[
         h('summary','群短时请求频率'),
         h('label',['短时主动占比（%）',h('input',{type:'number',min:0,max:100,step:1,value:edit.ratePercent,disabled:s.busy.value,
           onInput:e=>{edit.ratePercent=e.target.valueAsNumber;edit.dirty=true;}})]),
       ]),
     ]),
     h('small','美元金额最多六位小数。保存后立即生效。总额为 0 时点名可转备用，主动暂停使用主模型，服务器配置的额度豁免继续生效。'),
     edit.limits&&turnEditor(s,edit,model),
     conflict&&h('p',{role:'alert'},'服务器预算版本已变化，请核对当前生效金额后继续。'),
     h('div',{class:'form-actions'},[
       h('small',{role:'status'},edit.dirty?'有未保存的每日预算':'当前显示已保存的预算'),
       button('放弃预算草稿',()=>{s.budgetEdit.value=null;void s.refreshBudget();},s.busy.value||!edit.dirty),
       conflict&&button('核对最新预算后保留草稿',()=>{if(window.confirm('服务器当前预算为 USD '+budget.daily_usd+'。保留你的金额并以此版本重试？'))edit.guard=budget.guard;},s.busy.value),
       h('button',{class:'primary-button',disabled:s.busy.value||!edit.dirty||conflict,onClick:s.saveBudget},'保存每日预算'),
     ]),
   ]),
 ]);
}
const modelStages={decision:'判断',generation:'正文生成',model:'模型调用'};
const transportReasons={disconnected:'连接断开',timeout:'模型超时',cancelled:'请求取消',interrupted:'传输中断',
 connect:'连接失败',transport:'传输失败',response_too_large:'响应超出大小限制'};
const evidenceActions={catalog_info:'活动日程',story_registry:'剧情工具注册',story_search:'剧情搜索',story_read:'读取剧情',story_premise:'按给定关系推导',quote_image:'引用原图'};
const evidenceStatuses={story_not_configured:'剧情库未配置',registered:'已注册搜索和读取工具',prepared:'工具已加入待发请求',
 not_available:'语料不可用',source_unavailable:'来源暂不可用',no_results:'检索无结果',ok:'工具成功',
 budget_exhausted:'预算限制',result_in_context:'结果已放入后续上下文',paired:'已关联引用目标',
 provided:'前提来自群友',
 unpaired:'原图身份尚未关联',loaded:'原图已加载',unavailable:'原图未加载'};
const calendarEvidenceStatuses={ok:'已核对日程',partial:'只有相关或部分日程',no_results:'未找到所问日程',not_available:'日程暂不可用'};
const evidenceStatus=({action,status})=>(action==='catalog_info'?calendarEvidenceStatuses:evidenceStatuses)[status];
const personaReasons={approved:'已采用人工批准档案',story_not_configured:'剧情库未配置',approval_missing:'缺少人工批准',
 current_missing:'当前剧情发布不可用',revision_mismatch:'档案与语料版本不符',source_withdrawn:'档案来源已撤回',persona_withdrawn:'档案已撤回'};
const transportStages={connect:'连接',dns:'域名解析',upload:'上传',wait_headers:'等待响应头',read_body:'读取响应正文',complete:'传输完成'};
function attemptDetails(events){
 const stages=new Map(),transport=new Map();
 for(const event of events||[]){
   const data=event.data||{};
   if(event.kind==='attempt_stage')stages.set(data.attempt_id,data.stage);
   if(event.kind==='transport'){
     transport.set(data.attempt_id,data);
     if(data.model_stage)stages.set(data.attempt_id,data.model_stage);
   }
 }
 return {stages,transport};
}
function transportLine(data){
 if(!data)return null;
 const parts=[transportStages[data.stage]||data.stage,transportReasons[data.name],
    data.elapsed_ms==null?null:'总耗时 '+data.elapsed_ms+' ms',
    data.wait_headers_ms==null?null:'等待响应头 '+data.wait_headers_ms+' ms',
    data.input_images==null?null:'入模图片 '+data.input_images+' 张',data.http_version,
    data.http_status==null?null:'HTTP '+data.http_status,
    data.headers_received===false?'未收到响应头':null,data.provider_request_id];
 return h('p',parts.filter(Boolean).join(' · '));
}
const chatOutcomeLabels={
 proactive_skip:'本轮跳过接话',proactive_defer:'暂缓接话，等更多上下文',
 proactive_precheck_skipped:'初判前已跳过',proactive_generation_skipped:'生成阶段撤回回复',
 lightweight_context_required:'缺图片或引用上下文，已跳过',proactive_context_gap:'当前前文不完整，已跳过',
 lightweight_input_limit:'接话上下文过长，已跳过',lightweight_echo:'回复复述原话，已跳过',
 observation_replaced:'群聊有新进展，旧候选已取消',continuation_replaced:'收到后续补充，旧候选已取消',
 chat_settings_changed:'群交流设置已变化，已取消',conversation_ended:'交流已结束，已取消',
 policy_changed:'群策略已变化，已取消',scope_denied:'本轮群权限已撤销',chat_memory_deleted:'相关消息已删除，已取消',
 ack_context_revoked:'回执时上下文权限已撤销',candidate_expired:'接话机会已过期',
 proactive_stale:'群聊上下文已变化，旧候选已结束',
 quota_exceeded:'聊天额度已用完',primary_budget_exceeded:'主模型日预算已用完',
 chat_service_cost_limit:'本群小时费用额度不足',chat_service_daily_cost_limit:'本群日费用额度不足',
 chat_service_reservation_limit:'剩余额度不足以预留接话',chat_service_call_limit:'本群模型调用次数已达上限',
 chat_service_evaluation_limit:'本群接话判断次数已达上限',chat_service_reply_limit:'本群主动回复次数已达上限',
 proactive_evidence_budget_exhausted:'剩余额度不足以完成资料核对',tool_result_input_budget:'资料超出本轮上下文上限',
 generation_permission_denied:'初判后生成许可未获通过',policy_denied:'本轮模型许可未获通过',
 execution_timeout:'主动接话处理超时',queue_timeout:'主动接话排队超时',
 proactive_error:'主动评估失败',platform_reply_failed:'QQ 平台返回发送失败',
};
export const chatOutcomeLabel=outcome=>Object.hasOwn(chatOutcomeLabels,outcome)?chatOutcomeLabels[outcome]:undefined;

export function requestConclusion(detail){
 if(['uncertain','partial'].includes(detail.delivery_state))return '交付阶段 · 平台回执未齐，请核对 QQ 实收';
 const failedUploads=(detail.spans||[]).filter(span=>span.kind==='upload'&&span.outcome==='error');
 if(failedUploads.length){
   const last=failedUploads.at(-1);
   const elapsed=Number.isFinite(last.duration_ms)?'，最近一次耗时 '+(last.duration_ms/1000).toFixed(1)+' 秒':'';
   return '图片上传失败 '+failedUploads.length+' 次'+elapsed+'。请核对后续发送内容，平台回执可能对应文字回复。';
 }
 const outcome=chatOutcomeLabel(detail.chat_outcome);
 if(outcome&&!['execution_timeout','proactive_error'].includes(detail.chat_outcome))return outcome;
 const events=detail.chat_events||[],attempts=detail.model_attempts||[];
 const {transport}=attemptDetails(events);
 const started=attempts.filter(attempt=>attempt.started_at!=null).sort((a,b)=>a.started_at-b.started_at);
 const last=started.at(-1);
 const network=last?transport.get(last.attempt_id):events.findLast(event=>event.kind==='transport')?.data;
 if(network&&transportReasons[network.name]){
   return [last?'第 '+started.length+' 次模型尝试':'模型传输',network.http_version,
     transportStages[network.stage]||network.stage,transportReasons[network.name],
     network.elapsed_ms==null?null:'总耗时 '+network.elapsed_ms+' ms',
     network.wait_headers_ms==null?null:'等待响应头 '+network.wait_headers_ms+' ms'].filter(Boolean).join(' · ');
 }
 if(outcome)return outcome;
 if(detail.business_outcome==='unavailable'){
   const evidence=[...events].reverse().find(e=>e.kind==='evidence'&&['not_available','source_unavailable','no_results','budget_exhausted','story_not_configured','partial'].includes(e.data?.status));
   if(evidence)return '资料阶段 · '+evidenceStatus(evidence.data);
 }
 if(detail.delivery_state==='complete')return '交付阶段 · 平台已确认各部分发送';
 const terminal=[...events].reverse().find(e=>['finished','error','decision','control'].includes(e.kind)&&
   [e.data?.reason,e.data?.status,e.data?.decision].some(v=>eventText(v)&&v!=='success'));
 if(terminal){
   const data=terminal.data;
   return [data.stage&&({preparation:'准备',decision:'判断',generation:'生成',model:'模型',delivery:'交付'}[data.stage]||data.stage),
     eventText(data.reason)||eventText(data.status)||eventText(data.decision)].filter(Boolean).join(' · ');
 }
 return '';
}
function hasReplyData(event){
 const d=event.data;
 return event.kind==='task'&&d?.action==='result'&&
   ['reply_total','reply_confirmed','reply_source'].some(key=>Object.hasOwn(d,key));
}

function replyEvidence(event){
 const d=event.data;
 if(!hasReplyData(event)||!Object.hasOwn(d,'reply_total')||!Object.hasOwn(d,'reply_confirmed'))return '';
 const {reply_total:total,reply_confirmed:confirmed,reply_source:source}=d;
 // Counts cover linked sources, not agreement between prose and the source.
 if(![d.total,total,confirmed].every(n=>Number.isInteger(n)&&n>0&&n<=1e6)||
    total>2*d.total||confirmed>total||!['model','local'].includes(source)||
    (source==='model'&&confirmed!==total))return '未核实';
 return `${confirmed} / ${total}`;
}

function fieldProgress(event,showLookup=false){
 const d=event.data||{};
 if(event.kind==='research'){
   if(d.task_status==='no_task')return '未建资料任务';
   if(!d.task_status||!Number.isInteger(d.task_missing)||d.task_missing<0)return '字段进度未核验';
   if(showLookup&&d.task_status==='completed')return d.task_missing?'字段进度未核验':'字段已查齐';
   return [eventText(d.task_status),'待补字段 '+d.task_missing].join(' · ');
 }
 if(d.status==='cancelled')return '任务已取消';
 if(![d.total,d.completed,d.task_missing].every(Number.isInteger)||d.total<=0||d.completed<0||
    d.task_missing<0||d.completed+d.task_missing!==d.total)return '字段进度未核验';
 const progress=`${d.completed} / ${d.total}`;
 const status=showLookup&&d.status==='completed'?'':eventText(d.status);
 return [status,showLookup?'已查到字段 '+progress:progress,d.task_missing?'待补字段 '+d.task_missing:''].filter(Boolean).join(' · ');
}

function researchOutcome(data={}){
 // New events always record task_status. Older events only certify the result.
 const execution=data.execution_status||(data.task_status?data.status:null);
 const label=value=>value==='budget_exhausted'?'预算不足':eventText(value)||value;
 const result=data.status&&execution!==data.status?'工具结果 '+label(data.status):'';
 return {execution:label(execution),result,skipped:execution==='skipped'};
}

function executionProgressSummary(detail){
 const events=(detail.chat_events||[]).filter(e=>e.kind==='task'||e.kind==='research');
 if(!events.length)return null;
 const parts=`${detail.confirmed_parts} / ${detail.part_count}`;
 const delivery=detail.delivery_state==='complete'?'平台已确认 '+parts:
   ['uncertain','partial'].includes(detail.delivery_state)?'平台回执未齐 '+parts:
   detail.delivery_state==='closed_unsent'?'已结束，未发送':
   detail.delivery_state==='failed'?'发送失败':'尚未确认';
 const research=events.filter(e=>e.kind==='research').map(e=>researchOutcome(e.data));
 const ran=research.filter(r=>r.execution&&!r.skipped);
 const skipped=research.filter(r=>r.skipped).length;
 const tools=[ran.length&&`${ran.length} 次`,...new Set(ran.map(r=>r.execution)),
   skipped&&`未执行 ${skipped} 次`,research.some(r=>!r.execution)&&'执行未核验',
   ...new Set(research.map(r=>r.result))].filter(Boolean).join(' · ')||'没有查询记录';
 const last=events.at(-1),reply=replyEvidence(last);
 const items=[['送达',delivery],['工具执行',tools],['字段进度',fieldProgress(last,hasReplyData(last))]];
 if(reply)items.push(['资料关联',reply]);
 return stats(items);
}

export function executionView(detail){
 const attempts=detail.model_attempts,spans=detail.spans||[],routes=spans.filter(v=>v.kind==='model_route');
 const {stages,transport}=attemptDetails(detail.chat_events);
 const linked=new Set((attempts||[]).map(a=>a.attempt_id));
 const otherEvents=(detail.chat_events||[]).filter(e=>e.kind!=='transport'||!linked.has(e.data?.attempt_id));
 return h('section',[executionProgressSummary(detail),chatEventsView(otherEvents),h('h3','模型执行详情'),h('p',routes.length?routes.map(v=>reason(v.outcome)).join(' → '):'此记录未采集路由原因；以下按实际调用记录展示。'),
 attempts==null?h('p','模型账本不可用'):!attempts.length?h('p','没有模型尝试记录；不能据此推断未记录的历史调用。'):h('ol',attempts.map(a=>h('li',[h('strong',[modelStages[stages.get(a.attempt_id)],a.provider+' / '+a.model].filter(Boolean).join(' · ')),h('p',`状态 ${({reserved:'已预留',started:'调用中',settled:'已结算',released:'预留已释放'})[a.state]||a.state} · ${a.error_code||'无错误记录'} · ${a.duration_ms==null?'耗时未采集':a.duration_ms+' ms'}`),h('p',`输入 ${number(a.usage?.input_total)} · 缓存 ${number(a.usage?.input_cached)} · 输出 ${number(a.usage?.output_total)}`),h('p',`${a.price?.currency||''} ${money(a.reference_cost_micro)} · ${a.state==='released'?'未调用，预留已释放':a.state!=='settled'?'尚未结算':a.billing_incomplete?'用量不完整':'用量记录完整'} · ${a.price?.estimated?'登记估算价':'计价快照'}`),h('p',`工具类别：${a.tool_kind||'未采集'} · 预留 ${number(a.reserved_tokens)} 加权 Token`),transportLine(transport.get(a.attempt_id))]))),
 h('h3','处理与发送阶段'),h('ul',spans.filter(v=>v.kind!=='model_route').map(v=>h('li',`${v.kind} · ${v.duration_ms==null?'耗时未采集':v.duration_ms+' ms'} · ${v.outcome||'结果未采集'}`))),h('p',`平台确认 ${detail.confirmed_parts} / ${detail.part_count} 部分；平台回执不代表客户端已读。`)]);
}

const eventKinds={control:'接话判断',decision:'参与判断',task:'资料任务',tool:'资料工具',research:'资料补查',context:'交流上下文',image:'图片理解',error:'处理失败',finished:'处理结束',transport:'模型传输',persona:'人格选择',evidence:'资料链路',provider_chat:'实际模型请求'};
const providerStage={decision:'只判断是否接话',decision_and_generation:'判断并生成回复',
 generation:'生成回复',tools_available:'回答或调用工具',lookup:'公开资料检索'};
const eventValues={excluded_user:'命中不主动搭话名单',followup_disabled:'本群已关闭免 @ 续聊',platform_unapproved:'平台普通群收发尚未批准',followup_candidate:'窗口内的续聊候选',conversation_ended:'用户已结束交流',settings_saved:'交流设置已保存',window_expired:'续聊窗口已结束',observation:'群消息观察',continuation:'免 @ 续聊',settings:'交流设置',skip:'跳过',candidate:'等待语义判断',saved:'已保存',reply:'接话',respond:'接话',ignore:'跳过',set:'建立或更新',cancel:'取消',result:'结果',waiting:'等待补充',partial:'部分完成',completed:'资料已齐',cancelled:'已取消',ok:'成功',not_available:'数据不可用',no_results:'没有匹配资料',source_unavailable:'资料来源暂不可用',tool_timeout:'查询超时',query_source_changed:'资料版本已变化',knowledge_search:'知识库搜索',site_search:'Haneoka 搜索',site_read:'读取 Haneoka 资料',read_entity_fields:'读取对象字段',research_task:'连续资料任务',web_search:'联网搜索',observe:'观察',delivered:'已交给平台',failed:'失败',not_delivered:'未送达'};
Object.assign(eventValues,{defer:'暂不接话，等待更多上下文',conversation_busy:'正在处理另一位用户发起的交流',supplement_merged:'已合并同一用户的连续补充',budget_exhausted:'本次交流额度已用完',chat_service_cost_limit:'本群每小时费用额度不足（包含待核账占用）',chat_service_daily_cost_limit:'本群每日费用额度不足（包含待核账占用）',chat_service_reservation_limit:'剩余额度不足以预留判断和回复',chat_service_evaluation_limit:'本群每小时接话判断次数已达上限',chat_service_call_limit:'本群每小时模型调用次数已达上限',chat_service_reply_limit:'本群每小时主动回复次数已达上限',chat_service_cooldown:'尚在主动发起间隔内',service_disabled:'本群主动参与已关闭',success:'处理成功',proactive_skip:'本轮跳过',proactive_defer:'等待更多上下文',proactive_stale:'交流上下文已变化',model_protocol_error:'模型返回格式不符合要求',invalid_json:'判断结果格式无效',json_syntax:'结构化结果解析失败',non_text:'结果不是文字',loaded:'图片已读取',provider_unavailable:'模型服务暂不可用',quota_exceeded:'额度已用完',deadline:'处理超时',aborted:'处理已终止',expired:'请求已过期',haneoka:'Haneoka',knowledge:'已审核知识库'});
Object.assign(eventValues,{echo:'主动回复重复当前消息，已跳过',lightweight:'轻量纯文本上下文',lightweight_echo:'轻量回复原样重复，已跳过',
 chat_service_lightweight_skip:'消息不符合轻量纯文本范围',
 chat_service_lightweight_evidence_required:'明确求证，已跳过轻量接话',
 lightweight_context_required:'需要图片或引用上下文，已跳过轻量接话',
 lightweight_text_after_image:'只取最近一张图之后的文字',
 lightweight_initial:'轻量初判',lightweight_one_pass:'轻量一次判断'});
Object.assign(eventValues,{
 no_task:'未建资料任务',missing:'未找到对应资料',already_visible:'已在上下文中',
 unissued_evidence:'引用未发放',query_server_mismatch:'区服不符',skipped:'未执行',
 query_date_mismatch:'日期不符',query_version_mismatch:'版本不符',knowledge_scope_ambiguous:'资料范围不明确',
 query_difficulty_mismatch:'难度不符',query_entity_mismatch:'对象不符',tool_unregistered:'未提供该工具',
 tool_arguments_invalid:'参数无效',knowledge_context_unavailable:'无法沿用原资料范围',
 story_scope_mismatch:'剧情范围不符',story_handle_unissued:'未提供剧情候选',invalid_argument:'参数无效',
 knowledge_read:'续读知识库',calculate:'数值计算',song_analysis:'乐曲分析',story_search:'剧情搜索',
 story_read:'读取剧情',guide_search:'攻略目录搜索',guide_read:'读取 Haneoka 攻略',catalog_info:'活动日程',
});
const eventText=value=>eventValues[value];
eventValues.chat_service_pacing_limit='当前已释放额度不足，剩余额度将分时释放';
eventValues.chat_service_risk_limit='旧规则下累计风险额度不足';
eventValues.chat_service_risk_warning='旧规则下累计风险余额偏低';
export function chatEventsView(events,{group=false}={}){
 const visible=Array.isArray(events)?events.filter(e=>e.kind!=='attempt_stage'):[];
 if(!visible.length)return group?h('p',{class:'empty-copy'},'近期还没有交流判断或资料任务记录。'):null;
 // The same request may have logged a completed lookup before the final reply.
 // Only a single request detail can safely group events without request IDs.
 const replyRequests=new Set(visible.filter(hasReplyData).map(e=>e.request_id).filter(id=>!group||id));
 return h('div',{class:'conversation-events'},[h('h3',group?'近期交流记录':'交流处理记录'),
   group&&h('p',{class:'field-note'},'查看接话、跳过和资料补查的原因；只保留操作状态，不展示聊天正文。'),
   h('ol',visible.map(event=>{const data=event.data||{},parts=[];
     if(event.kind==='research'){
       const {execution,result,skipped}=researchOutcome(data);
       const state=skipped?'工具未执行':execution?'工具执行 '+execution:'执行未核验';
       parts.push(eventText(data.action)||data.action,state);
       if(result)parts.push(result);
       parts.push('查询时 '+fieldProgress(event,replyRequests.has(event.request_id)));
     }else if(event.kind==='task'){
       parts.push(eventText(data.action),fieldProgress(event,hasReplyData(event)||replyRequests.has(event.request_id)));
       const reply=replyEvidence(event);
       if(reply)parts.push(reply==='未核实'?'资料关联未核实':'资料关联 '+reply);
     }else{
       for(const key of ['name','action','decision','status','reason','source'])if(eventText(data[key]))parts.push(eventText(data[key]));
     }
     const closing={closing_time:'已到收尾时间，停止检索',closing_calls:'剩余模型次数留给回答',closing_tools:'工具次数已用完，开始总结',closing_quota:'额度不足，尝试用已有资料回答',web_round_limit:'已达到本轮联网次数上限'};
     if(event.kind==='control'&&closing[data.status])parts.splice(0,parts.length,closing[data.status]);
     if(event.kind==='transport'){
       parts.push(transportStages[data.stage]||data.stage);
        if(transportReasons[data.name])parts.push(transportReasons[data.name]);
     }
      if(event.kind==='evidence'){
       parts.length=0;
       parts.push(evidenceActions[data.action],evidenceStatus(data));
     }
     if(event.kind==='persona'){
        parts.push(data.reason==='approved'?'已采用人工批准档案':'使用基础人格');
        if(data.reason!=='approved'&&personaReasons[data.reason])parts.push(personaReasons[data.reason]);
        if(data.persona_version)parts.push(data.persona_version);
      }
     if(event.kind==='provider_chat'){
       const context=data.context||{};
       parts.push(providerStage[data.stage],data.model,
         data.persona_reason==='not_used'?'未使用聊天人格':
         data.persona_reason==='approved'?personaReasons.approved:'基础人格（'+personaReasons[data.persona_reason]+'）');
       if(context.observed)parts.push(`群观察 ${context.observed} 条`);
       if(context.images)parts.push(`图片 ${context.images} 张`);
     }
     if(data.continuation)parts.push('免 @ 续聊');
     if(data.window_seconds!=null)parts.push(`窗口 ${data.window_seconds} 秒`);
     if(data.research_fallback)parts.push('知识库后继续补查 Haneoka');
     if(!['task','research'].includes(event.kind)&&data.total!=null)parts.push(`字段进度 ${data.completed||0} / ${data.total}`);
     if(data.entities!=null)parts.push(`${data.entities} 个对象`);
     if(!['task','research'].includes(event.kind)&&data.task_missing!=null)parts.push(`待补字段 ${data.task_missing}`);
     if(data.elapsed_ms!=null)parts.push(`耗时 ${number(data.elapsed_ms)} ms`);
     if(data.messages!=null)parts.push(`上下文 ${data.messages} 条`);
     if(data.input_images!=null)parts.push(`输入图片 ${data.input_images} 张`);
     if(data.loaded_images!=null)parts.push(`读取图片 ${data.loaded_images} 张`);
     if(data.delivered!=null)parts.push(data.delivered?'已交给平台':'未交给平台');
     if(data.day_paced_available_micro!=null&&data.risk_limit_micro==null)parts.push('日内可用 USD '+money(data.day_paced_available_micro));
     if(data.risk_available_micro!=null)parts.push('风险余量 USD '+money(data.risk_available_micro));
     if(data.risk_round_micro!=null)parts.push('本模式每轮预留 USD '+money(data.risk_round_micro));
     if(data.risk_unknown_micro!=null)parts.push('待核 USD '+money(data.risk_unknown_micro));
     if(data.risk_reserved_micro!=null)parts.push('在途 USD '+money(data.risk_reserved_micro));
      if(data.requested_cost_micro!=null)parts.push('本次所需 '+money(data.requested_cost_micro));
      if(data.available_cost_micro!=null)parts.push('当时可用 '+money(data.available_cost_micro));
      if(data.unknown_cost_micro!=null)parts.push('当时待核 '+money(data.unknown_cost_micro));
     return h('li',[h('div',{class:'event-heading'},[h('strong',eventKinds[event.kind]||'交流事件'),h('time',stamp(event.observed_at))]),h('p',parts.join(' · ')||'状态已记录'),h('details',[h('summary','技术记录'),h('code',JSON.stringify({request_id:event.request_id,kind:event.kind,...data}))])]);
   }))]);
}

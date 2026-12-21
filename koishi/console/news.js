// One owner draft for the news workspace and group detail. Only explicit saves can change subscriptions.
import { h, reactive, watch } from './runtime.js'

const kinds={original:'原创',repost:'纯转推',reply:'回复',quote:'引用'}
const labels={preview:'仅预览 · 不会补发',pending:'等待处理',ready:'译文已生成',retry:'等待重试',budget:'额度或频率受限',manual:'等待补发确认',
  success:'平台已受理',uncertain:'回执待核实',failed:'发送失败',cancelled:'已停止',sending:'发送中',review:'需要核对',
  context_required:'需核对完整上下文',unsupported_media:'需核对媒体',incomplete:'正文不完整',changed:'正文有变化',translating:'翻译中'}
const clone=v=>JSON.parse(JSON.stringify(v))
const tags=v=>[...new Set(v.split(/[,，]/).map(t=>t.trim()).filter(Boolean))]
const stamp=v=>v?new Date(v*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'尚未检查'
const blankGroup=id=>({id,enabled:false,tags:[],include:[],exclude:[]})
const matches=(g,a)=>!g.exclude.includes(a.handle)&&(g.include.includes(a.handle)||g.tags.some(t=>a.tags.includes(t)))
const act=(name,run,disabled=false,primary=false)=>h('button',{type:'button',class:primary?'primary':'',disabled,onClick:run},name)
const check=(label,value,fn)=>h('label',{class:'news-check'},[h('input',{type:'checkbox',checked:value,onChange:e=>fn(e.target.checked)}),label])
const field=(name,value,set,extra={})=>h('label',[name,h('input',{value,onInput:e=>set(e.target.value),...extra})])
const options=(name,value,pairs,set)=>h('label',[name,h('select',{value,onChange:e=>set(e.target.value)},pairs.map(([v,t])=>h('option',{value:v},t)))])
const note=text=>h('p',{class:'news-note'},text)
const block=(title,parts)=>h('section',{class:'news-block'},[h('h2',title),...parts])
const row=(...parts)=>h('div',{class:'news-row'},parts)
const setMember=(array,item,on)=>on?[...new Set([...array,item])]:array.filter(t=>t!==item)
const tabs=['运行概览','关注管理','群订阅','资讯历史','翻译管理','获取与运行设置']

export function newsWorkspace(s){
  const fresh=()=>({tab:0,busy:false,snapshot:null,draft:null,notice:'',gid:'',handle:'',offset:0,owner:false,filter:'',conflict:false})
  const x=reactive(fresh())
  let generation=0,held=null
  // Keep only an unsaved configuration across a lost connection. Never cache posts or receipts.
  const logout=s.logout
  s.logout=async()=>{held=null;await logout();held=null}
  watch(s.logged,logged=>{if(!logged){if(dirty())held={draft:clone(x.draft),rev:x.snapshot.rev};generation++;Object.assign(x,fresh())}},{flush:'sync'})
  const dirty=()=>!!x.draft&&JSON.stringify(x.draft)!==JSON.stringify(x.snapshot.config)
  async function load(change=null,offset=x.offset){
    if(!s.logged.value||x.busy)return
    const version=generation
    x.busy=true;x.notice=''
    try{
      const result=await s.rpc(change?'news/change':'news/read',{offset,...(change?{change}:{})})
      if(version!==generation||!s.logged.value)return
      x.owner=true
      if(held){
        x.draft=held.draft
        x.conflict=held.rev!==result.rev&&JSON.stringify(x.draft)!==JSON.stringify(result.config)
        held=null
        x.notice=x.conflict?'后台设置已更新，原草稿已保留。请核对后重新读取。':'已重新连接，请核对草稿。'
      }else if(!change&&dirty()){
        x.conflict=x.conflict||result.rev!==x.snapshot.rev
        if(x.conflict){x.notice='设置已在另一处更新。已保留这里的草稿，请核对后放弃草稿并重读。';return}
      }else{x.draft=clone(result.config);x.conflict=false}
      x.snapshot=result;x.offset=offset
      if(change)x.notice='已从后台读回最新状态。'
    }catch(err){
      if(version!==generation)return
      const msg=String(err?.message||err)
      if(msg.includes('unauthorized')){s.suspend();return}
      if(msg.includes('owner_required')){held=null;Object.assign(x,fresh());x.notice='仅站点所有者可管理资讯。请退出后使用所有者口令登录。'}
      else if(msg.includes('news_conflict')){x.conflict=true;x.notice='设置已变化。请核对草稿并重新读取。'}
      else if(/news_(account|config|size|names|group)/.test(msg))x.notice='未保存，请检查名称、分组、频率和费用上限。每个账号最多 12 个分组，名称不超过 30 个字。'
      else x.notice=change?'操作未确认，已保留草稿。请刷新核对配置和记录，不要重复提交。':'资讯服务暂不可用，请检查连接及后端版本。'
    }finally{if(version===generation)x.busy=false}
  }
  function change(action,data){
    return load({id:crypto.randomUUID().replaceAll('-',''),rev:x.snapshot.rev,action,data:clone(data)})
  }
  function save(){
    const cfg=x.draft
    const audience=cfg.groups.filter(g=>g.enabled).map(g=>g.id+' · '+cfg.accounts.filter(a=>a.enabled&&a.translate&&a.types.length&&matches(g,a)).length+' 个账号')
    if(window.confirm(['保存全部资讯设置？',cfg.enabled?'开启公开动态采集':'停止新采集及发送',
      '已选订阅群',...audience,'翻译月上限 '+cfg.currency+' '+(cfg.monthly/100).toFixed(2),
      '只有已单独交接且允许主动通知的群才能发送。'].join('\n')))void change('save',cfg)
  }
  function add(){
    const handle=x.handle.trim().replace(/^https?:\/\/(?:www\.)?(?:x|twitter)\.com\//i,'').replace(/^@/,'').replace(/\/$/,'').toLowerCase()
    if(!/^[a-z0-9_]{1,15}$/.test(handle)||x.draft.accounts.some(a=>a.handle===handle)){
      x.notice='请填写有效且未添加的 X 账号或主页地址。';return
    }
    x.draft.accounts.unshift({handle,label:handle,enabled:true,minutes:15,tags:[],types:Object.keys(kinds),translate:true})
    x.handle='';x.filter='';x.notice='账号已加入草稿。首次检查只记录起点。'
  }
  function accounts(cfg){
    return block('关注管理',[
      row(field('账号或主页',x.handle,v=>x.handle=v,{placeholder:'@bang_dream_on'}),act('添加账号',add,!x.handle.trim())),
      field('筛选关注列表',x.filter,v=>x.filter=v,{type:'search',placeholder:'账号、显示名或分组'}),
      ...cfg.accounts.filter(a=>[a.label,a.handle,...a.tags].join(' ').toLowerCase().includes(x.filter.toLowerCase())).map(a=>{
        const status=x.snapshot.sources[a.handle]
        return h('details',{key:a.handle,class:'news-item'},[
          h('summary',a.label+'  @'+a.handle+' · '+(a.enabled?'每 '+a.minutes+' 分钟':'已暂停')+
            (status?.error?' · 获取异常':'')+(a.tags.length?' · '+a.tags.join(' / '):'')),
          note('最近成功检查（北京时间） '+stamp(status?.success)+(status?.error?' · '+status.error+'，已保留上次进度':'')),
          row(check('启用关注',a.enabled,v=>a.enabled=v),check('自动翻译',a.translate,v=>a.translate=v)),
          row(field('显示名称',a.label,v=>a.label=v,{maxlength:40}),
            field('分组，用逗号分隔',a.tags.join('，'),()=>{},{onInput:undefined,onChange:e=>{a.tags=tags(e.target.value);prune(cfg)}}),
            field('间隔（分钟）',a.minutes,v=>a.minutes=Number(v),{type:'number',min:2,max:1440})),
          row(...Object.entries(kinds).map(([k,t])=>check(t,a.types.includes(k),on=>a.types=setMember(a.types,k,on)))),
          note('需要完整上下文的回复、引用和长文先保留在历史中，未确认前不自动发送。'),
          act('移除关注',()=>{cfg.accounts=cfg.accounts.filter(b=>b!==a);prune(cfg)})])
      }),!cfg.accounts.length&&note('添加后可在此设置分组、类型和检查间隔。')])
  }
  function prune(cfg){
    const valid=cfg.accounts.flatMap(a=>a.tags)
    for(const g of cfg.groups){
      g.tags=g.tags.filter(t=>valid.includes(t))
      for(const key of ['include','exclude'])g[key]=g[key].filter(n=>cfg.accounts.some(a=>a.handle===n))
    }
  }
  function subscriptions(cfg,fixed){
    const known=s.groups.value?.sections?.groups?.data||[]
    const ids=[...new Set([...known.map(r=>r.group_id),...cfg.groups.map(g=>g.id)])]
    const id=fixed||x.gid||ids[0]
    const g=cfg.groups.find(g=>g.id===id)||blankGroup(id)
    const update=(key,v)=>{g[key]=v;if(!cfg.groups.includes(g))cfg.groups.push(g)}
    const selected=cfg.accounts.filter(a=>a.enabled&&a.translate&&a.types.length&&matches(g,a)).map(a=>a.label)
    return block('资讯订阅',[
      !fixed&&ids.length>0&&options('选择群',id,ids.map(k=>[k,(known.find(i=>i.group_id===k)?.policy?.label||'群')+' · '+k]),v=>x.gid=v),
      !id?note('在群管理中选择一个已观察群，再进入资讯订阅。'):h('div',[
        row(check('本群自动转发',g.enabled,v=>update('enabled',v))),
        note(!x.snapshot.handoff.includes(id)?'此群尚未交接，保存订阅也不会发送。'+(x.snapshot.policies[id]===false?'群策略也已暂停主动通知。':''):
          x.snapshot.policies[id]===false?'群策略已暂停主动通知。':'每次发送前将核对群许可。'),
        h('h3','整组订阅'),note('新加入分组的账号会自动纳入，单独排除优先。'),
        row(...[...new Set(cfg.accounts.flatMap(a=>a.tags))].map(t=>check(t,g.tags.includes(t),on=>update('tags',setMember(g.tags,t,on))))),
        ...cfg.accounts.map(a=>row(options(a.label+' @'+a.handle,g.exclude.includes(a.handle)?'exclude':g.include.includes(a.handle)?'include':'auto',
          [['auto','跟随分组'],['include','单独订阅'],['exclude','排除']],v=>{
            for(const k of ['include','exclude'])update(k,setMember(g[k],a.handle,k===v))
          }))),
        note('选中账号 · '+(selected.join('、')||'暂无'))])])
  }
  function history(){
    return block('资讯历史',[
      !x.snapshot.history.length&&note('还没有新动态。首次关注不会补发历史。'),
      ...x.snapshot.history.map(v=>h('details',{class:'news-item',key:v.id},[
        h('summary','@'+v.handle+' · '+kinds[v.kind]+' · '+stamp(v.stamp)+' · '+(labels[v.reason]||v.reason)),
        note('原作者 @'+v.author+' · '+v.media+' 件媒体 · '+v.post),
        h('p',{class:'news-copy'},v.original),
        v.preview&&h('div',[h('h3','纯文字预览'),h('p',{class:'news-copy'},v.preview)]),
        !v.deliveries.length&&note('无新增发送任务。请核对订阅、过滤类型或本群已有记录。'),
        ...v.deliveries.map(d=>row(h('span','群 '+d.gid+' · '+(d.part?'附件 '+d.part:'正文')+' · '+labels[d.status]+(d.receipt?' · 回执 '+d.receipt:'')),
          ['manual','failed'].includes(d.status)&&act(d.status==='manual'?'确认补发':'重试失败部分',()=>{
            if(window.confirm('确认向群 '+d.gid+' 提交这条动态的对应待处理部分？'))void change(d.status==='manual'?'approve':'retry',{event:v.id,group:d.gid})
          },dirty()))),
        row(['review','budget','retry'].includes(v.reason)&&act('重新排队翻译',()=>{
          if(window.confirm('翻译可能产生费用。成功后已有订阅任务将继续。'))void change('translate',{event:v.id})
        },dirty()),act('撤回资讯',()=>{if(window.confirm('移除同一原帖及关联来源并停止后续发送？不撤回 QQ 已发消息。'))void change('remove',{event:v.id})},dirty()))])),
      row(act('上一页',()=>load(null,x.offset-10),!x.offset),h('span','第 '+(x.offset/10+1)+' 页'),act('下一页',()=>load(null,x.offset+10),!x.snapshot.more))])
  }
  function view(fixed){
    const cfg=x.draft, data=x.snapshot
    const content=()=>[
      ()=>block('服务状态',[
        row(check('启用资讯服务',cfg.enabled,v=>cfg.enabled=v)),
        note('首次检查只记录起点。没有交接的群只保留预览，不影响现有转发。'),
        !cfg.monthly&&note('翻译预算为零，只采集原文，不会生成新译文。'),
        h('div',{class:'news-metrics'},[['关注账号',cfg.accounts.length],['已选订阅群',cfg.groups.filter(g=>g.enabled).length],
          ['待发部分',data.pending],['需核对',data.review]].map(([t,n])=>h('div',[h('span',t),h('strong',n)]))),
        h('h3','最近检查'),...Object.entries(data.sources).map(([name,r])=>row(h('strong','@'+name),h('span',stamp(r.checked)),h('span',r.error||(!r.success?'等待首次检查':'正常')),r.due>0&&h('span','下次计划 '+stamp(r.due)))),
        note('免费来源 · FxTwitter　已交接 '+data.handoff.length+' 个群。X 官方接口预算为 0 元。'),
        data.error&&note('后台任务异常，请检查服务日志。'),
        !data.agent&&note('当前未启用 Taki Agent，翻译将等待。')]),
      ()=>accounts(cfg),()=>subscriptions(cfg,fixed),history,
      ()=>block('翻译管理',[options('翻译模型',cfg.model,[['main','跟随主模型'],['fallback','使用已配置的备用模型']],v=>cfg.model=v),
        note('已保存模型 · '+(data.model?.name||'未配置')+'　'+(data.model?.currency||'')),
        note('沿用已核对的翻译术语。原视频不翻译。月上限为零时仅收集，不调用模型。'),
        row(options('计费币种',cfg.currency,[['USD','美元'],['CNY','人民币']],v=>cfg.currency=v),
          field('每月上限（元或美元）',cfg.monthly/100,v=>cfg.monthly=Math.round(Number(v)*100),{type:'number',min:0,step:.01})),
        note('本月已用及预留 · '+Object.entries(data.costs).map(([k,v])=>k+' '+v.toFixed(4)).join(' / ')),
        note('需与模型计费币种一致，同时受已有全局限额约束。查看具体译文请打开资讯历史。')]),
      ()=>block('获取与运行设置',[note('仅免费来源 · FxTwitter。获取失败将退避并保留断点，不自动调用付费 X 接口。每个账号的频率在关注管理中调整。'),
        field('同群连续推送间隔（秒）',cfg.interval,v=>cfg.interval=Number(v),{type:'number',min:5,max:3600}),
        note('全天推送。故障恢复后，6 至 24 小时的动态放慢发送，超过 24 小时需在历史中确认。')])
    ][fixed?2:x.tab]()
    return h('div',{class:'news-workspace'},[
      !fixed&&h('h1','资讯中心'),
      row(act('刷新资讯',()=>load(),x.busy),cfg&&act('保存资讯设置',save,x.busy||!dirty()||x.conflict,true),
        dirty()&&act('放弃草稿',()=>{x.draft=clone(data.config);x.conflict=false;void load()},x.busy),
        dirty()&&h('span','未保存')),
      x.notice&&h('p',{role:'status',class:'page-message'},x.notice),
      !cfg&&note(x.busy?'正在读取资讯设置…':'使用站点所有者身份登录后可读取。'),
      cfg&&!fixed&&h('div',{class:'filter-tabs'},tabs.map((t,i)=>h('button',{'aria-pressed':x.tab===i,onClick:()=>x.tab=i},t))),
      cfg&&h('fieldset',{disabled:x.busy},[content()])])
  }
  return {load,view,dirty}
}

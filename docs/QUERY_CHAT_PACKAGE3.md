# 查询聊天 v3：包 3 模型路由与用量账

包 3 从包 2B `524c588749254fe1f3dba5ccc5c6ebb1206b720f` 继续。实现位于 Python 业务后端；Koishi 只增加慢提示交付，继续拥有当前平台与群策略的许可。此文说明工程行为，不代表正式百科、真实 QQ 身份、模型账号或上线验收已经通过。

## 入口与结果

当前入口、工具选择和权限边界见[聊天架构](CHAT_AGENT_ARCHITECTURE.md)。直接指令和续查使用本地服务。自由提问交由已启用的聊天 Agent。同一条消息只进入一次聊天流程。

每次模型调用：验证上下文／审核依据 → 预留用户与群额度 → 获取新的执行许可 → 再查上下文／依据／许可期限 → 持久标记 started → HTTP。每次完整重走，不复用上次许可；无自动修复、HTTP 重试或数据源切换。新一轮按全局每日主模型美元预算选择 DeepSeek 备用的例外见 [运行手册](CHAT_AGENT_RUNBOOK.md#每日主模型预算与-deepseek-备用)，已开始轮次不切模型。当前许可绑定同一个账务 attempt ID。

资料检索和可见上下文见[检索维护规范](RAG_MAINTENANCE.md)。模型和工具的请求上限见[运行手册](CHAT_AGENT_RUNBOOK.md)。

## 配置与启用条件

后端读取 `OURNOTES_AI_PROFILE_FILE` 指向的管理员保护文件；新版查询密钥单独来自 `OURNOTES_QUERY_AI_API_KEY`。旧 `AI_API_KEY`／`AI_MODEL`／`AI_BASE_URL` 继续服务旧公告等调用。密钥不会进入 profile 文件、`repr`、状态或导出。文件须原子替换且修改 `config_version`；已受理请求继续用自己的快照。版本与文件摘要在新账本登记，跨重启不能用同一版本替换内容。

配置结构如下。占位符必须由实际能力证据、登记价格及可信身份绑定替换；此示例不提供可上线的报价或平台证明。

```json
{
  "schema": "taki-model-config/1",
  "instance_id": "your-instance",
  "app_id": "your-app",
  "profile": {
    "provider": "deepseek",
    "model": "verified-model-name",
    "wire_profile": "deepseek-chat-v1",
    "config_version": "config-1",
    "capability_evidence": "admin-acceptance/model-probe-id",
    "price": {
      "currency": "USD",
      "input_rate": "REPLACE_WITH_INTEGER_MICRO_CURRENCY_PER_MILLION",
      "cached_rate": "REPLACE_WITH_REGISTERED_RATE",
      "output_rate": "REPLACE_WITH_REGISTERED_RATE",
      "reference_rate": "REPLACE_WITH_FIXED_REFERENCE_RATE",
      "pricing_version": "registered-price-1",
      "fetched_at": "REPLACE_WITH_UNIX_TIMESTAMP",
      "estimated": true,
      "source": "registered-default"
    }
  },
  "bindings": [
    {"kind": "group", "conversation_id": "trusted-group-id", "user_id": "trusted-member-id",
     "subject": "verified-player-1", "evidence_ref": "admin-acceptance/unified-identity-proof"},
    {"kind": "c2c", "conversation_id": "trusted-private-id", "user_id": "trusted-private-id",
     "subject": "verified-player-1", "evidence_ref": "admin-acceptance/unified-identity-proof"}
  ]
}
```

同一个受信 subject 才能共享群／私聊额度。不同群的绑定也须明确登记。不从昵称、头像或裸 ID 推断同人。v1／v2 没有绑定时返回 `identity_unverified`；配置中的证据引用由管理员提供，结构校验不等于平台实测已经通过。

v3（`taki-model-config/3`）在 v2 的 `secret`、`groups`、`bindings` 之外要求 `group_admissions`：最多 128 个 `{"conversation_id":"verified-platform-group-id","evidence_ref":"admin-acceptance/group-proof"}`。管理员核验真实网关身份后，可明确放行该群全员；不支持通配符，也不使用 QQ 群号码替代平台群标识。其他群和未绑定私聊继续拒绝。网关验签／认证、每次模型调用的动态许可、群策略及用量预留不变。

群成员的稳定 subject 由 `group_subject(instance_id, app_id, conversation_id, user_id)` 生成，跨重启保持一致；个人额度分别计算，全群共享群额度。显式绑定优先。经核验的同一账号私聊绑定必须使用已有群成员的 subject，才能共用个人额度且保留历史用量。不同群的成员身份不自动合并。控制台保存配置时原样保留受保护的群准入列表，不能通过额度编辑扩大准入。

撤销准入须原子写入新配置版本；此前已受理请求仍按其配置快照处理，如需立即停止模型调用须同时撤销网关许可。回退到只支持 v1／v2 的代码前恢复对应受保护配置；保留用量账和身份核验／批准／撤销记录，不清空额度。旧代码拒绝 v3 配置，不会自动放开权限。

目前 wire profile 为 `deepseek-chat-v1`、`openai-chat-v1`、`openai-responses-v1`、`openrouter-chat-v1`，端点分别固定在官方 HTTPS 域名；不接受玩家或配置中的自定义 URL，也不跟随重定向。文本 Chat Completions 与 OpenAI Responses 分别适配；DeepSeek 请求显式设置 `thinking: {"type":"disabled"}`，响应若仍含非空 reasoning_content，继续按不支持的协议拒绝并保留用量。`openai-responses-v1` 固定访问 `https://api.openai.com/v1/responses`，支持显式 `reasoning_effort`（例如 `high`）、单个函数工具及加密推理项的进程内往返；缓存／推理 token 纳入原用量账本。输出预算包含推理 token，最大 8192，展示文本上限保留。DeepSeek thinking 工具链仍不支持，不能靠改模型名声称支持。没有 profile／密钥／能力证明／价格时不启动 AI。

知识生成提示词区分事实资料日期与整理／访问／批准日期，按证据声明的共通机制范围回答，同时保留实体、材料数和日期条件。省略号及示例凭据不视为真实泄露；代办账号操作请求使用固定拒绝答复，不追加凭据状态判断或操作建议。这些生成约束仍需真实模型逐题验收，不能代替既有证据、权限和响应校验。

可选工程默认：`max_input_tokens=32768`、`max_output_tokens=768`（允许 64–1536）、`user_daily_limit=100000`、`group_daily_limit=1000000`。这些是实现默认，不是用户选定的额度。输入按文本 wire 序列化 UTF-8 大小加 framing 余量上界检查，并预留该上界及最大输出；实际能力验收须覆盖所选模型的分词与输出上限。每可信用户 10 秒最多进入 3 个 AI 请求；第二次生成不算新请求。`parallel_control` 默认 false，仅已证实支持的 OpenAI／OpenRouter 组合可设 true；`cache_usage=true`、`reasoning_usage=false` 按真实响应能力登记，不能把缺失计数填为零。

OpenRouter 配置启用后，后台从官方 models API 刷新本模型价格；失败或收费维度不适用时保留登记的估算默认价。其他 provider 使用登记默认价，不从 OpenRouter 或第三方网站借价。币种及参考单位固定于账本，换成不兼容单位会拒绝新预留，不能混算或自动猜汇率。配置页面和主动能力测试属于包 4；本包不在页面打开时发付费探测。

原生协议和用量字段依据：[OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)、[DeepSeek Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/)、[DeepSeek completion](https://api-docs.deepseek.com/api/create-chat-completion/)、[OpenRouter models](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties)。官方文档说明协议，不能证明当前账号或所选模型实际支持。

## 新账本

`usage-v1.sqlite3` 独立于旧次数账、发送事实账和公告账；Python 单进程独占写。保存 request／attempt、HMAC 用户／群键、provider／model／配置版本、价格快照、预留、started、用量、精确费用、错误分类及时间；不保存原始 OpenID、问题、回答、工具参数或密钥。稳定盐仅存该账本私有元数据。

用量账本在独占所有权并校验 schema／namespace 后、首次到期结算前，幂等建立 started 稀疏索引、用户／群时间窗覆盖索引、request_id 诊断索引与群日额度索引。群时间窗索引必须与 `(day,group_key)` 配套，避免无统计信息时群日额度改扫整群历史；保留原 `(day,user_key,group_key)`。此更新只增加索引，schema 仍为 1，旧代码可读写；创建中断后重开补齐，失败则初始化失败。保持原事务、FULL 同步、journal mode 与维护频率，不自动执行 ANALYZE／VACUUM。首次启动须预留建索引时间与空间。

价格单位为整数“微货币／百万 Token”，额度为固定参考输入价格的等价 Token。设非缓存输入、缓存输入、输出数量为 `i,c,o`，对应单价为 `pi,pc,po`，参考单价为 `pr`：

- 加权额度：`(i*pi + c*pc + o*po) / pr`。
- 参考成本（微货币）：`(i*pi + c*pc + o*po) / 1000000`。

两者都用有理数保存，不用浮点累积。缓存包含在总输入中，reasoning 包含在总输出中，不重复相加。`total_tokens` 单独存在时不猜分项价格；缺失部分记 partial／unknown，只结算能确认的分项。失败、参数错误、撤权、超时、QQ 失败都不会抹掉已确认用量。

原子检查全机器人每日 $2.5 主模型美元预算及用户与群的当日已用量＋在途预留，再创建 attempt。DeepSeek 不占主模型预算，但不跳过原加权额度；美元预算与备用配置见运行手册。未 started 的失败释放预留；收到明确响应后按真实可确认用量结算、释放余额。北京时间日界线以实际 started 时刻归属，跨午夜重新检查新日预算。价格刷新不重算历史 attempt。

重启仅释放未 started 的预留；started 未结算项保留至开始后 5 分钟，再标为未知并保留未知 token／联网费用上界。不会重放 HTTP。晚到可信用量按同 attempt 幂等补结，可导致余额为负，之后停止新 AI。已结算事实冲突可诊断，不能覆盖成另一组计数。

管理员现有 overview 的 `service` 提供 `native_model` 和 `weighted_usage` 只读状态，包括 unknown／partial、估算价、账务不完整与参考成本；玩家不显示 Token、额度数字或费用。未知用量可能低估消耗，参考成本不是供应商账单或硬费用上限。

## 验证与后续门槛

既有测试文件扩展覆盖原生 HTTP（隔离 loopback 服务）、权限与额度、日界线、失败用量、撤审及晚 ACK、超时与晚到用量、固定配置、同工具分组和正文隐私。Koishi 禁网探针验证实际安装适配器的发送序号及慢提示并行许可轮询。完整回归、架构与 wheel／sdist 安装记录绑定交付提交，不用隔离夹具声称真实资源／模型／QQ 通过。

上线仍需：真实模型工具与 usage 能力、真实跨场景身份映射、正式审核百科、真实回复引用／按钮／QQ 客户端送达，以及包 4–5 的控制台和整体验收。此包不编写百科正文，不合并或部署。

U3 来源有效期：公告快照的绝对有效期传递到回复、分块、回退与 ACK 主题，过期后停止发送和事实续用；晚到 ACK 只保留发送事实。关联证据保留每类关系的 source_complete、known_count、returned_count、truncated；只有明确完整且未截断的空集合才证明没有关联。歌名直出遇到多个候选或未知完整性返回 partial 与未完成说明。

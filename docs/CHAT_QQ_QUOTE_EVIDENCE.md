# QQ 引用图与撤回事件证据

核对日期：2026-10-29。证据来自腾讯公开 SDK 的源码及其问题记录，未登录账号、未发 QQ 消息，也未捕获本项目真实网关事件。现有 V1 已有图片读取与按 scope 缓存能力；**真实 QQ 引用图片入口尚未验通，不能据此宣称引用图全链路完成。** 运行时仍须遵守已配置且经过核对的 adapter profile。

## 入站与出站字段

腾讯 [Python SDK DTO](https://github.com/tencent-connect/qqbot-agent-sdk/blob/main/src/qqbot_agent_sdk/dto.py#L132-L170) 把入站引用表示为 `message_type=103`，引用内容在 `msg_elements` 中，元素可带 `msg_idx/content/attachments`。其 [parse_message](https://github.com/tencent-connect/qqbot-agent-sdk/blob/main/src/qqbot_agent_sdk/dto.py#L409-L462) 从原消息读取 `message_scene/message_type/msg_elements`；[群事件解析](https://github.com/tencent-connect/qqbot-agent-sdk/blob/main/src/qqbot_agent_sdk/event_parser.py#L118-L138) 保留这些字段。

腾讯 [Node SDK 原始群事件类型](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/protocol/types.ts#L254-L278) 同样含上述三个字段。[事件分发](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/protocol/gateway/event-dispatcher.ts#L224-L257) 将引用作为 `GROUP_AT_MESSAGE_CREATE` 或 `GROUP_MESSAGE_CREATE` 中的消息类型处理，当前已查 SDK 未声明单独的 quoted 事件名。

`message_reference.message_id` 在此 Python SDK 中位于[出站 MessageToCreate](https://github.com/tencent-connect/qqbot-agent-sdk/blob/main/src/qqbot_agent_sdk/dto.py#L278-L323)，用于发送引用。旧 botpy 的[共用频道/私信类型](https://github.com/tencent-connect/botpy/blob/master/botpy/types/gateway.py#L41-L68) 也有 `message_reference`，但共用类型或基类存在该属性，不能单独证明 QQ 群入站事件提供相同字段和语义。不能把出站字段直接套用到群入站引用。

## 已实现的文字预览和缺失提示

网关读取原始 QQ 事件中 `message_type=103` 的首个元素。文字限 4 KiB，须与同会话已关联原事件正文摘要相同才会经 `quoted_text` 传递。引文不参与点名分类，也不能证明作者身份。客户端的图片标签、Markdown、文字 URL 和单独的 `message_reference` 均不能授权下载。若只能核验文字，回答可明确说明只看到了文字。无法读图时，单独的图片辨认请求提示重发原图。个人后端声明 `chat_quote_hint_v1` 时，`quote_hint` 只传达有图或有不可读引用，不携带地址或权限。

当前引用短追问优先使用可见引文。锚点已经失效时，可用预览作为当前回合材料，仍以未知原作者处理。已知撤回、范围清理及发送前复检继续生效。若使用了无可信原消息时间的失效锚点预览，派生回复只在该回合准备和发送。账本保留请求及回执，派生正文不进入聊天审计、候选、历史投影、续接任务或回复锚点。只剩不可读引用的点名短追问说明具体缺口。明确要翻译或辨认图中文字时，只有文字预览且读不到图，就直接说明缺图。另问独立问题时只将新问题交给对应处理路径。查询翻页和确认回执按原合同。

## 原消息 ID 与引用索引

Node SDK [parseRefIndices](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/protocol/gateway/event-dispatcher.ts#L98-L139) 从 `message_scene.ext` 提取 `msg_idx=` 和 `ref_msg_idx=`；引用类型 103 存在 `msg_elements[].msg_idx` 时使用其中的索引作为被引索引。普通消息也可能带 `msg_idx`，而原消息业务 ID 仍是 `d.id`。这两个身份不能直接混用。

其 [quoteRef](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/middleware/quote-ref.ts#L124-L187) 把当前消息的 `msgIdx` 与 `messageId/senderId` 记录关联，再查询被引索引。腾讯仓库中的[引用索引问题 #7](https://github.com/tencent-connect/qqbot-nodejs/issues/7) 截至本次读取仍开放，报告普通/被引索引不一致及多级引用出现 `TMP_` 值。该问题是报告者的可复现记录，不是腾讯确认所有账号均有相同行为的公告；它足以说明不能仅凭字段名称宣布本项目关联已验证。

个人后端声明 `qq-msg-idx-v1` 时，群聊及有原图的私聊可以使用经过核对的引用。原消息须先通过 Koishi 的权限检查和后端接纳。同一实例、应用、会话类型和会话内，网关最多保留 2048 条关联，按原事件及到达时间中较早者计算 298 秒。只接受唯一对应较早事件的索引。临时索引、冲突、过期、跨群和仅有外链的引用不能建立图片关联。优先通过 `reference` 读取已接收的原图，沿用原消息 ID、发言者、时效和删除检查。仅有索引而没有可读取的原图时提示重发，不要求平台扩大消息读取权限。

原事件和本次引用都没有索引时，只能核验同会话此前唯一出现的相同图片组合，按顺序比对每张的 MIME 和完整 URL 摘要。这种匹配不授予原消息身份，也不能关联文字。

## 当前回合读取引用附件

腾讯 [SDK 示例](https://github.com/tencent-connect/qqbot-agent-sdk/blob/main/examples/e2e_test.py#L526-L542) 使用类型 103 首个元素的结构化附件。原消息已通过网关校验但无可用原图缓存时，显式聊天可用与原图匹配的这组附件。除完整摘要匹配外，已协商且唯一命中原索引的结构化附件允许单一 `rkey` 变化，前提是 `fileid` 唯一且非空、其他 URL 字段和 MIME 完全相同。只保存指纹，绝不从预览中解析下载地址。原图和引用图的 `//` 地址都先补 HTTPS，再做同一组 QQ 来源和附件校验。

个人后端声明 `chat_quote_images_v1` 时，只有已准入且识图获批的显式聊天才读取 `quoted_attachments`。直接图和引用图共用[聊天图片限额](CHAT_IMAGES_V1.md)。未取得可核验的原消息、平台只发占位符或签名失效时，可能仍需重发原图。独立 botpy 入口处理查询指令，不接入个人聊天模型。

这种附件可能没有可核验的原消息 ID、作者或时间。模型会收到独立的引用图片材料，图片和基于它的回复只用于本轮，不写入图片缓存、聊天审计、回复锚点或续聊。由于无法识别被撤回的原消息，有删除或整群清理记录的会话会跳过这种未关联附件。可信引用仍使用独立的原消息关联路径。真实账号能否取得有效图片需实机验收，QQ 仅提供预览或签名过期时仍需重发原图。

## 同时出现新图和引用图

明确只看一方时读取对应图片。两边都有图片且目标不清时，先向模型提供本轮可选的 `current_image_ids` 和 `quoted_image_handle`，通过 `image_read` 选取。未关联的引用附件只有临时标识。读取时仍核对授权、数据量、时限和来源，已关联图片的签名刷新只适用于原图。

引用图缺失时，不把新图当成旧图回答。缺失的图片可以请用户重发，能独立回答的附加问题会继续处理。离线验证覆盖模拟接收、工具选择和发送前检查，真实 QQ 收发仍待验证。

## 已关联原图的签名变化

双方协商 `chat_quote_refresh_v1` 和 `qq-msg-idx-v1` 后，显式聊天可在 `reference` 旁传递 `refresh_attachments`。后端要求同一会话内仍有有效的原消息图片记录，再逐张核对顺序、MIME、双方都有的尺寸和字节数，以及除唯一非空 `rkey` 值外的完整地址。原图缓存命中时直接复用，只有原附件元数据时才临时用新地址取图。仍沿用原作者、图片 ID、消息时间和过期时间，原消息被删除、过期或被缓存驱逐后，不能用新地址恢复。旧端或报文超限时保留原引用。

离线重放用同一 `fileid` 的旧地址返回 403、新地址返回 200，只验证网关和后端对这种输入的处理。未验证真实 QQ 是否会返回可用的新签名，也不会主动申请续签或从文字中取链接。

## 群消息撤回仍未核实

当前 [Node SDK 网关事件表](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/protocol/gateway/constants.ts#L57-L91) 未列出 QQ 群消息撤回事件。旧 botpy [Intents](https://github.com/tencent-connect/botpy/blob/master/botpy/flags.py#L186-L214) 与[分发实现](https://github.com/tencent-connect/botpy/blob/master/botpy/connection.py#L125-L198) 的 `MESSAGE_DELETE/PUBLIC_MESSAGE_DELETE/DIRECT_MESSAGE_DELETE` 对应频道及频道私信；群/C2C 事件表列出消息创建、机器人入退群和主动消息授权状态，不能据此推出群撤回回执已经接入。`GROUP_DEL_ROBOT` 是机器人退群，也不是消息删除。

本次没有找到并核实群撤回原始事件、授权条件或本项目适配器回执，因此结论为“未验证”，不声称平台一定不提供。频道删除事件、HTTP 删除接口或本地记忆删除成功，也不能证明收到 QQ 群原消息撤回通知。未经相应证据，长期记忆可提供用户授权的本地删除与到期清理，但不能宣称会自动跟随 QQ 撤回。

继续验收需取得脱敏的普通图、引用图、连续/多级引用和群原消息撤回事件，核对 profile、事件名、索引与原 `d.id`、scope、作者、过期及删除效果。合成样例只验证解析和隔离逻辑，不替代真实事件合同。

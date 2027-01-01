# L2 Query — 请求到可信结果

## Responsibilities

解析确定性命令和结构化参数，消歧、保留条件、筛选资料和分页。捕获结果供文字与图片复用。

## Non-Responsibilities

不从模型取得游戏事实，不绘图或发送消息，不负责上游 schema 和缓存维护。同步实现由 Data 承担，但 Query 的某些读取会触发 Data I/O，因此“不管理缓存”不等于“绝无副作用”。

## Core Contracts

`/查活动` 通过 `CommandResult.activity` 返回当前活动文本，不请求排行。合同见 [统一来源说明](../docs/HANEOKA_UNIFIED.md)。

活动榜线以 `QuerySpec.cutoff_request` 和结果的可选 `cutoff: CutoffAnswer` 接入，图文共用不可变快照。直接与自然语言入口均保留区服、活动和榜单范围（单曲展示本期全部课题曲）、趋势／附近／区间／离散模式及目标排名；只有趋势读取曲线历史，查询观测写入仍由来源负责。详见[查询实现](ournotes_bot/query/L2-2.md)。

QQ 与 Rendering 共用查询契约，契约的维护归查询模块。

[聊天 Agent](../docs/CHAT_AGENT_ARCHITECTURE.md) 在应用层完成工具选择、模型许可和预算检查。

## Dependencies

Application 和 QQ → Query → Data。明确指令不依赖模型客户端。

Rendering 消费结果契约，不应由 Query 导入 Rendering。根入口与专项结果保留既有函数内回边。

## State / Side Effects

有限连续查询保存可见 ID／难度、完整条件和版本，至多30个选择。平台／会话／用户隔离、600秒过期及完整发送确认规则保持，重启清空；不保存SDK消息、图片或历史库。

确定性路径主要计算与读取，但详情补全可能联网；别名解析读取本地 JSON。

## Failure / Degradation Boundaries

未知实体、歧义、空集合、索引不完整、上游不可用分别保留语义；不删除条件来“查到结果”。模型失败不能变为事实答案。未配置或额度不可用时，明确指令仍可工作。

## 当前实现与边界

`commands.py` 和 `structured_query.py` 保留在包根。专项实现位于 `query/`。

向上阅读：[仓库 L1](../L1.md)。源码文件头提供唯一 L3，具体行为与字段以实现为准。

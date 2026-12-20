# Navi 上下文压缩管理说明

本次优化于 2026 年 12 月 19 日完成，基于 `campus-cross-platform` 分支的 `831b7d8`。实现只调整上下文组装、检查点保存和当前作业内的工具结果清理，没有新增依赖、数据库字段或用户设置，也没有改变审批权限、Outbox、会话 ID 和原始消息。

## 原有实现的问题

优化前，`Agent.history()` 在未压缩消息超过 40 条或正文字符超过 16000 时，调用真实模型压缩 `rows[:-8]`，再固定保留最后 8 条。摘要以 `{"summary": 文本, "protected": 状态快照}` 保存在 `sessions.summary`，下一次请求把整个 JSON 拼入系统提示。它已经能保留待审批引用并保持原始历史，但有几个可以改善的地方。

- 当前有效记忆、目标、任务和待审批动作已由系统提示中的“当前有效状态”实时组装，压缩摘要又携带一份完整 `protected` 快照，同一份状态会被模型读两遍，状态越大多花越多 token。
- 16000 字符阈值只计算消息正文，没有计算摘要本身和用户附带的引用资料。持续滚动后，摘要与尾部可能继续超预算。
- 自动压缩总是保留最后 8 条。如果未压缩消息不超过 8 条但已经超长，`rows[:-8]` 是空列表，本轮会丢失旧摘要的本地值。若尾部个别消息很大，下一次请求仍会立即再次触发压缩。
- 摘要只有自由文本要求，没有固定的保留字段。压缩输入只取角色和正文，忽略了附件引用；同时把 `protected` 的完整内容再次发给摘要模型。
- 单次对话最多可进行 5 次模型请求。多轮工具调用中，前面轮次的原始工具结果会一直留在活动消息列表里，即使它们已经处理过并可重新取得。

## 采用的方案

采用适合 Navi 本地 Gateway、同时服务 Messages 与 Chat Completions 的分层管理方式。

1. 工具输出按需清理。最近一轮工具结果和较小的回执保留，较早的大段成功结果移出活动上下文，原始结果继续留在 SQLite。
2. 长会话采用结构化滚动检查点。固定字段保存目标与约束、事实与决定、进展、待办、审批与限制、精确引用。检查点持续吸收新增消息，原始消息不删除。
3. 预算感知地保留最近消息。触发预算同时计入已有摘要、消息正文、引用资料；检查点生成后保留最多 8 条最近消息，过大时继续把尾部最旧的消息纳入摘要，始终保护当前用户消息。
4. 确定性状态与模型叙事分离。当前记忆、目标、任务和待审批动作每轮从 SQLite 实时组装，模型只读取检查点的叙事正文；`protected` 引用仍写入摘要记录供追溯，但不重复发给模型。

这套组合优先处理工具结果和重复状态，再做有损摘要，符合官方第一手实践把工具结果清理、压缩、外部记忆和按需读取分开的思路。Navi 还支持用户自定义的多种模型连接，因此采用本地可移植实现，没有绑定某一家供应商的原生压缩接口。设计参考：[Anthropic 上下文工程](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents)、[Anthropic Cookbook 的 memory、compaction 与 tool clearing 对比](https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools)、[LangChain Deep Agents 上下文工程](https://docs.langchain.com/oss/python/deepagents/context-engineering)、[OpenAI Compaction](https://developers.openai.com/api/docs/guides/compaction)。

## 实现位置

| 文件 | 职责 |
|---|---|
| [backend/navi/context_management.py](../backend/navi/context_management.py) | 预算计算、近期尾部选择、检查点解析与渲染、引用投影、工具结果清理的纯函数 |
| [backend/navi/agent.py](../backend/navi/agent.py) | 接入 `compact()`、`history()`、系统提示和模型工具循环，写入压缩与清理审计 |
| [engineering/verification/tests/test_context_management.py](../engineering/verification/tests/test_context_management.py) | 检查点、旧摘要兼容、预算、重复状态、引用、超大消息和工具结果清理的回归测试 |

`compact()` 继续调用当前作业配置的模型，并像以前一样经过 `reserve_call()` 计入作业和每日预算。模型返回的用量仍写入 `usage`。本次没有改动模型协议、提示缓存策略或供应商调用参数。

### 结构化检查点

摘要模型只返回一个 JSON 对象，六个键固定为字符串数组：

| 键 | 保存内容 |
|---|---|
| `goal` | 当前对话目标、用户要求、约束和禁止事项 |
| `facts` | 已确认事实、关键决定、重要更正及原因 |
| `progress` | 已经完成并验证的工作与结果 |
| `pending` | 未完成工作、下一步、未解决问题和风险 |
| `approvals` | 待审批、已拒绝、已取消事项和审批边界 |
| `references` | 精确名称、数字、时间、路径、错误原文、来源或对象 ID |

`pack_summary()` 把合法结构渲染成带中文小标题的正文，并以版本 2 保存：

```json
{
  "version": 2,
  "summary": "目标与约束：\n- ...",
  "checkpoint": {"goal": ["..."], "facts": ["..."], "progress": [], "pending": ["..."], "approvals": [], "references": []},
  "protected": {"memories": [], "goals": [], "pending_actions": [], "pending_tasks": []}
}
```

`protected` 沿用原字段结构，包含当前有效目标、任务、待审批动作等确定性快照。后续请求只读取 `summary` 或由 `checkpoint` 渲染的正文，`protected` 不拼入系统提示。当前有效状态由 Gateway 的 `context()` 实时组装，因此压缩之后目标、记忆或待审批动作发生变化时，以最新数据库为准。

兼容有内容的普通文本摘要与旧存储格式。空白、全空检查点、无效对象或超过 4000 字符的摘要正文会导致压缩失败，保留旧摘要和进度。压缩请求不转发流式片段。每批序列化输入最多 48000 字符，按消息顺序处理，下一批读取上一批的摘要。单条历史放不下时明确失败，不跳过该条。全部成功才写入新检查点。

`protected_references` 提供目标、任务和审批的简要信息，不发送记忆正文。旧摘要和保护引用合计占用超过输入上限的三分之一时，改为各类前 80 个 ID 和总数。普通聊天的当前记忆、目标、任务分别使用 6000 字符预算，优先保留输入中明确提及 ID 或完整标题的记录。超限时提供简要字段及部分数据提示，待审批动作保持完整。此限制不影响本机清单、批量操作与审批执行。

历史中用户附带的引用资料会进入摘要输入，单条正文最多展示 1600 字符，每条消息最多 4000 字符，并标记截断。原始引用记录仍保存在消息的 `references_json` 中。这是有损压缩的一部分：摘要模型看不到引用全文的段落，后续需要精确原文时应回原消息或来源核对。

### 预算与近期尾部

`should_compact(rows, summary)` 的条件是未压缩消息超过 40 条，或已有叙事摘要字符数加所有未压缩消息的 `message_text()` 字符数超过 16000。`message_text()` 与真正组装会话消息时使用同一格式，包含用户附带的引用资料，因此预算覆盖实际会进入模型的内容。

触发后，`split_compaction()` 先取最多最近 8 条，为摘要预留旧摘要长度与 4000 字符中的较大值，计入同角色合并的分隔符，再把超预算的最旧消息移到摘要输入。当前消息和引用始终完整保留，即使单独加上摘要已经超过预算。没有可压缩的较早消息时，不调用压缩模型，不清空已有摘要。

自动压缩后，`summary_through` 指向实际被写入摘要的最后一条消息，下一轮只读取它之后的消息。手动 `compact` 会压缩当前压缩指令之前的全部未压缩消息，不套用自动阈值。压缩沿用原会话 ID，历史消息不删除、不重写。

阈值沿用项目原来的字符口径。它跨协议稳定，不需要引入分词依赖，但不等同于各模型 tokenizer 的精确 token 数。设置页的用量统计继续以供应商实际回传的 usage 为准，阈值可在后续根据真实轨迹评估后调整。

### 工具结果清理

模型工具循环每次调用模型前执行 `prune_tool_results()`：

- 最新一轮 `tool_result` 原样保留，保证刚取得的 ID、结果和错误可用于下一步。
- 只处理白名单内较早的只读查询，超过 1200 字符时尽量保留 ID、标题、时间、状态和分页信息，无法全部容纳时标记 `partial`。写入回执和未知工具保持原样。
- 对应的 `tool_use` 块、工具名和参数保留，失败结果和小型回执保留，避免丢失否定、错误和确认信息。
- 原始完整结果仍由 `call_tool()` 写入 `tool_calls` 表和审计事件。模型确需细节时可重新调用同名工具，重复调用按现有规则计入工具调用次数。

清理只作用于单次作业的活动消息列表，不改写历史消息表，不产生额外模型调用。实际清理时写入 `context.tool_results_cleared` 审计事件，包含清理数量和节省字符数。

### 审计字段

`session.compacted` 事件保留原有 `session_id`、`through_message_id`、`message_count` 和 `protected`，新增：

- `trigger`：`automatic` 或 `manual`；
- `retained_messages`：压缩后保留的近期消息数；
- `before_chars`：触发前摘要正文加活动消息的字符量；
- `summary_chars`：压缩后摘要正文的字符量；
- `structured`：模型输出是否解析为结构化检查点；
- `batches`、`model_input_tokens`、`model_output_tokens`：批次数及各批次回传的用量之和。

这些字段只进入本机审计与验证，不新增前端入口或用户可见设置。

## 验证结果

新增的 6 项离线测试覆盖以下行为。

| 测试 | 验证内容 |
|---|---|
| `test_checkpoint_parser_and_legacy_summary_fallback` | 六字段 JSON、代码围栏、非法结构和纯文本降级；版本 2 保存、`protected` 兼容及旧摘要读取 |
| `test_compaction_uses_structured_checkpoint_and_does_not_duplicate_protected_context` | 压缩输入含引用且有界；不含完整记忆正文；压缩后只注入摘要正文；同一记忆正文在系统提示中只出现一次；审计字段正确 |
| `test_auto_compaction_counts_summary_and_keeps_budgeted_recent_tail` | 旧摘要计入预算；不满 8 条但超预算时仍能把较早消息纳入摘要；保留最近尾部并推进 `summary_through` |
| `test_oversized_single_current_message_does_not_drop_existing_summary` | 当前单条消息超大且无更早消息可压缩时，不产生无意义压缩调用，旧摘要仍进入下一轮系统提示 |
| `test_oversized_old_tool_results_are_cleared_but_kept_in_local_audit` | 两轮工具调用中较早的大结果变为占位符，最新一轮和工具调用块保留；原始结果仍在 SQLite；写入清理审计 |
| `test_tool_result_pruning_keeps_latest_round_and_small_receipts` | 小回执保留，较早的大结果清理，最新一轮不清理 |

验证命令（Windows 原生环境沿用启动脚本的 UTF-8 设置）：

```powershell
$env:PYTHONUTF8 = '1'
& '.\.venv-win\Scripts\python.exe' -m pytest -q engineering/verification/tests/test_context_management.py
& '.\.venv-win\Scripts\python.exe' -m pytest -q
```

本次实际结果：新增测试 6 项通过；全量离线测试 418 项通过，1 条现有 Starlette 与 httpx TestClient 弃用警告，耗时 305.01 秒。测试使用仓库现有离线替身，没有调用真实 DeepSeek API，因此只能证明预算、持久化、组装和清理逻辑正确，不能证明具体模型在真实对话中生成检查点的质量。真实模型摘要质量仍需使用真实配置另行验收。

## 边界

- 摘要为有损压缩，结构化字段也不能保证真实模型没有遗漏；提示明确要求保留约束、否定、待审批和未完成工作，并保留原始消息与完整引用记录用于核对。
- 预算按字符计算，不感知各模型 tokenizer；自动压缩每批多一次模型请求，继续受单作业 5 次模型请求、每日预算、超时和失败处理约束。
- 工具结果清理只处理当前作业里较早的单条超大成功结果，不处理最新一轮、失败结果和历史消息表。清理后重新取数会增加工具调用计数，且只在可重新调用的当前作业内有效。
- 本次没有新增向量记忆、跨会话长期记忆、模型原生 context editing 或新的界面入口，这些不属于本次问题范围。

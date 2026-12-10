# 对话模型与工具协议

后端通过 Chat Completions 调用对话模型。调用方分别决定两件事：这轮可以使用哪些工具，以及最终答复需要什么格式。普通回复可以是自然语言，也可以先提出媒体请求。记忆提取和回访的结果会改变持久化状态，每次请求都要随包发送严格的 JSON Schema。[对话端口](../backend/src/youjian/providers/chat.py) · [SDK 请求组装](../backend/src/youjian/providers/inference_clients.py)

## 一轮消息如何经过模型

```mermaid
sequenceDiagram
    participant G as ConversationGraph
    participant R as MediaTools 与命令注册表
    participant M as 对话模型
    participant J as TurnProcessor 与 JobStore
    G->>R: 根据设置取本轮可用工具
    R-->>G: OpenAI function 定义列表
    G->>M: 消息历史、本轮输入和工具列表
    alt 模型直接回答
        M-->>G: 1～3 条文本气泡
    else 模型请求媒体
        M-->>G: 带 ID、函数名和参数的调用列表
        G->>R: 校验并逐项分派
        R-->>G: 每个 ID 对应一条回执，以及选中的媒体
        G->>M: 追加原助手调用和全部工具回执
        M-->>G: 最终回复
    end
    G-->>J: TurnPlan
    J->>J: 立即提交首条多气泡回复，后台依次发布剩余气泡
```

`MediaTools.for_settings` 按服务配置与用户开关筛选命令。普通对话可用照片、视频、语音三种工具。回访只会提供语音工具。第一次模型请求可以同时提出多项调用。第二次请求携带原助手消息和所有工具回执，不再提供工具；若模型继续要求调用，后端按上游异常处理。这一限制使每轮工具执行有明确的结束条件。[工具分派](../backend/src/youjian/agent/tools/calls.py) · [对话图](../backend/src/youjian/agent/graph.py)

## 媒体工具的统一输入与输出

每个工具都是一个 Pydantic 命令类。类上声明 `name`、`kind`、`service` 和 `description`，模型字段描述工具参数。注册表按函数名选择命令，同一个类负责生成发给模型的 Schema，并校验模型实际返回的参数。[命令定义](../backend/src/youjian/agent/tools/registry.py)

| 函数名 | 参数 JSON | 服务与执行条件 |
| --- | --- | --- |
| `send_photo` | `{"prompt":"窗边那碗刚做好的面","framing":"scene"}` | 需要图片服务。场景描述须含非空白字符，最多 1000 字符。 |
| `send_video` | `{"prompt":"我站在窗边向镜头招手","framing":"selfie"}` | 需要视频开关及视频服务。附件处理器根据取景方式组装文生视频的文字提示词。 |
| `send_voice` | `{}` | 需要语音开关及合成服务。普通多气泡回复合成为一段语音，附在最后一条。单条语音和照片或视频的语音配文沿用原有发送方式，配文在视觉附件就绪后作为一段语音发送。 |

主动分享和应用户邀请拍摄使用同一组工具。`framing` 决定取景方式。自拍照片会把本轮头像首帧发给图像供应商。视频的 `selfie` 和 `scene` 都只发送文字描述。以短视频为例，后端在 `tools` 数组中发送以下函数定义。

```json
{
  "type": "function",
  "function": {
    "name": "send_video",
    "description": "根据文字生成并发送一段角色自拍或第一人称短视频。",
    "strict": true,
    "parameters": {
      "type": "object",
      "properties": {
        "prompt": {"type": "string", "description": "要拍摄的场景、构图和自然动作"},
        "framing": {"type": "string", "enum": ["selfie", "scene"], "description": "角色本人出镜选 selfie，第一人称只拍景物或物品选 scene。"}
      },
      "required": ["prompt", "framing"],
      "additionalProperties": false
    }
  }
}
```

三种工具的调用都使用 OpenAI 的 `id`、`type` 和 `function` 字段。`function.arguments` 在线路上是 JSON 字符串。下面是助手消息中 `tool_calls` 的一个元素。

```json
{"id":"call_1","type":"function","function":{"name":"send_video","arguments":"{\"prompt\":\"雨点落在窗台上\",\"framing\":\"scene\"}"}}
```

分派器按调用顺序逐项返回 `role: "tool"` 消息。每条消息使用原来的 `tool_call_id`，`content` 是序列化后的 `ToolReceipt`。

```json
{"role":"tool","tool_call_id":"call_1","content":"{\"status\":\"queued\"}"}
```

工具返回 `queued` 时，模型可以先写好配文。后端暂存配文，等选中的媒体都已发布，再使用独立的文字消息或语音发送。配文说的是照片或视频里的事，例如「现在正对着画板改稿子呢」。对话层会过滤「等下就能看到」一类发送预告，语音合成使用同一份配文。只有通过工具参数校验、符合本轮设置的调用才会进入生成队列。

回执按以下顺序判定。函数未知或本轮未开放，返回 `unavailable`。用户明确拒绝该类媒体，返回 `declined`。本轮已接受同类媒体，返回 `duplicate`。参数校验失败，返回 `invalid`。其余有效请求返回 `queued`。只有最后一种会进入媒体计划。真正入库发生在 `TurnProcessor` 提交回复时。服务端读取模型响应时会拒绝空 ID 或重复 ID，避免回执对应不清。[调用读取](../backend/src/youjian/providers/chat.py) · [回复提交](../backend/src/youjian/application/replies.py)

## 模型 JSON 的请求契约

工具参数使用 `tools[].function.strict = true`。记忆提取和回访等业务 JSON 额外传入 `response_format.type = "json_schema"` 和 `response_format.json_schema.strict = true`。语音回访的一次请求可以同时携带这两种约束。普通聊天在系统提示词中要求返回 `bubbles`，兼容代码围栏里的 JSON 和模型直接返回的纯文本。[OpenAI 工具调用](https://developers.openai.com/api/docs/guides/function-calling) · [OpenAI 结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs)

| 用途 | Schema 名称 | 成功结果与业务校验 |
| --- | --- | --- |
| 从本轮对话提取记忆 | `memory_extraction` | 根对象只有 `operations` 数组。每项包含 `action`、`target_id`、`kind`、`fact`、`event_at`、`follow_up_after` 六个字段。`add` 的目标为 null，`update` 和 `invalidate` 必须引用已有记忆。事件的跟进时间须晚于发生时间。 |
| 决定是否回访问候 | `visit_decision` | 返回 `should_greet`、`resolved_event_ids`、`greeting_text`。问候时须有正文并能对应本次到期事件；静默时正文为 null。若选了语音，提交工具回执后的请求仍使用同一 Schema。 |
| 修复问候所指的事件 | `visit_event_repair` | 仅返回 `resolved_event_ids`。针对已写好的问候，最多选择一个本次候选 ID。一次修复仍无法确定事件时，保留待跟进状态。 |

修复事件 ID 时，SDK 收到的 `response_format` 如下。

```json
{
  "type": "json_schema",
  "json_schema": {
    "name": "visit_event_repair",
    "strict": true,
    "schema": {
      "type": "object",
      "properties": {"resolved_event_ids": {"type": "array", "items": {"type": "string"}}},
      "required": ["resolved_event_ids"],
      "additionalProperties": false
    }
  }
}
```

当问候正文无法对应任何候选事件时，模型应返回下面的结果。

```json
{"resolved_event_ids":[]}
```

模型字段有空值语义时，请求仍把该字段列入 `required`，并在类型上允许 null。每个对象都设置 `additionalProperties: false`。工具与响应使用同一个 `strict_model_schema` 从 Pydantic 模型生成 SDK 请求，采用 OpenAI 与方舟的通用结构约束。服务端收到响应后另行检查 UUID、长度、日期和当前有效的事件。供应商报错、拒绝作答或输出截断时，按失败处理，任何重试均保留原 Schema。[Schema 生成](../backend/src/youjian/agent/structured.py) · [记忆操作](../backend/src/youjian/models/memory.py)

```mermaid
flowchart LR
    Types["Pydantic 命令或结果类型"] --> Schema["strict_model_schema"]
    Schema --> Tool["工具参数 · function.parameters"]
    Schema --> Format["结构化答复 · response_format"]
    Tool --> SDK["OpenAI 或方舟 SDK"]
    Format --> SDK
    SDK --> Check["本地类型和业务校验"]
    Check --> Memory["有效记忆操作"]
    Check --> Visit["能对应候选事件的问候决定"]
    Check --> Media["已接受的媒体命令"]
```

记忆提取失败只影响本次后台提取。单个操作有误时，保留同批中的有效操作，并记录接受和丢弃的数量。回访收到无效正文或上游错误时，由访问服务记录原因；有正文却无法确认事件归属时，保持静默。使用语音问候的模型还须支持同一请求内同时指定工具和结构化答复。模型拒绝请求时可在日志中检查 `error_code`：`provider_refused` 表示拒绝作答或触发内容过滤，`provider_incomplete_response` 表示结构化响应未正常结束。端点不支持相应参数时，应在设置中更换支持该能力的模型。[记忆提取](../backend/src/youjian/agent/memory.py) · [回访判断](../backend/src/youjian/agent/visit.py) · [方舟结构化输出](https://console.volcengine.com/ark/region%3Acn-beijing/docs/structured-output-beta)

## 修改协议后的验收

1. 修改工具时，在命令类中同时定义参数与服务，并在注册表登记。检查 SDK 最终发出的函数名、`strict`、必填字段和额外字段策略。对一次多工具调用，逐个核对第二次请求里的原调用 ID 和回执。[工具协议测试](../backend/tests/test_media_tools.py)
2. 修改模型结果时，同时核对首次请求、工具回合后的请求和补救请求。给模型返回缺失字段、未知事件或截断输出，检查日志和数据库，确认没有写入错误记忆或发送错问候。[两种 SDK 的请求测试](../backend/tests/providers/test_structured_output.py) · [对话与回访回归](../backend/tests/test_agent_flow.py)
3. 修改附件执行时，检查语音显示、视频发布顺序和重启恢复。工具已返回 `queued` 时，分别暂停图片和视频服务，检查照片、视频都在各自成品就绪后可读。两者均发布后才允许同轮文字或语音出现在后续游标。[端到端对话测试](../backend/tests/test_conversation.py) · [延期发布测试](../backend/tests/storage/test_deferred_video.py)

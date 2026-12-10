# 又见前后端设计

又见的主界面是用户和虚拟女友的一段长期对话。发出的消息保存后就显示为气泡。每条公开消息有独立 ID。用户发送的录音显示为播放气泡，对话模型读取转写文本。小又用语音回复时，朗读稿保存在模型上下文中。[C4 架构](architecture.md)

## 实现顺序与模块边界

| 步骤 | 实现位置 | 交付给下一层的内容 |
| --- | --- | --- |
| 1. 定义数据类型 | `models/common.py`、`chat.py`、`memory.py`、`settings.py` | 消息由有序的 `parts` 构成，通过 `type` 区分文字、三种媒体和错误。配置分为服务端设置、公开视图和局部更新三种表示。接口层据此校验请求，存储层复用同一组类型。[数据模型](../backend/src/youjian/models/) · [HTTP 契约](openapi.yaml) |
| 2. 建表并实现存储 | `storage/schema.py`、`database.py`、`transcript.py` 及各存储模块 | `ChatStore` 提供发送回执、访问回执和分页。`JobStore` 把队列状态和本轮公开结果放在同一写事务内。[表定义](../backend/src/youjian/storage/schema.py) · [持久化测试](../backend/tests/storage/) |
| 3. 接入模型 | `providers/`、`agent/` | 适配器把 SDK 响应转换为 `ChatTurn`。对话图产出 `TurnPlan`，记忆提取产出记忆操作，回访评估产出问候决定。模型层只提出媒体计划，附件由后台生成。[模型与工具协议](model-protocol.md) |
| 4. 装配用例与消费者 | `application/`、`workers/`、`main.py` | `MessageSender` 接受消息，`TurnProcessor` 处理已接受的回合，`VisitService` 提交回访。`main._services` 构造依赖，启动回复、记忆和三种媒体的五个消费者，在关闭时取消并等待协程退出。[应用装配](../backend/src/youjian/main.py) |
| 5. 接上网页 | `frontend/src/App.tsx`、`chat/`、`settings/`、`api/`、`shared/` | `App` 向两页传递头像、设置状态和通知方法。页面通过 API 客户端提交操作并消费公开消息；音频播放和后台告警供两页复用。[前端入口](../frontend/src/App.tsx) |

## 前端页面与消息状态

聊天和设置共用角色头像与设置。用户从聊天页切到设置页时，聊天页保留在组件树中，暂时隐藏并停止轮询。返回时可以从上次读到的位置继续取消息。页面使用 React 状态和自定义 Hook 管理这些行为。[页面入口](../frontend/src/App.tsx) · [聊天页](../frontend/src/chat/ChatPage.tsx)

```mermaid
flowchart TB
    App["App"] --> Chat["ChatPage · 聊天"]
    App --> Settings["SettingsPage · 偏好、AI 服务、角色"]
    App --> Shared["useSettings · 共享设置、串行保存"]
    Chat --> Composer["ChatComposer · 文字和录音输入"]
    Composer --> Recorder["useRecorder · 浏览器麦克风"]
    Composer -->|提交给聊天页| Messages["useMessages · 发送、翻页、轮询"]
    Chat --> Messages
    Chat --> Bubble["MessageBubble · 按消息内容显示气泡"]
    Chat --> Drawer["MemoryDrawer · 查看记忆"]
    Settings --> Card["ServiceCard · 配置和测试服务"]
    Messages --> API["api/client · HTTP 请求与错误处理"]
    Drawer --> API
    Card -->|测试服务| API
    Shared --> API
    API -->|同源 /api/v1| Server["FastAPI"]
```

设置接口每次保存都返回完整快照。用户连续修改两项设置时，`useSettings` 按提交顺序发送请求，防止较早的快照覆盖刚保存的值。输入草稿留在输入组件内，消息历史、分页游标和等待回复的标记由 `useMessages` 管理。[设置状态](../frontend/src/settings/useSettings.ts) · [输入组件](../frontend/src/chat/ChatComposer.tsx) · [消息状态](../frontend/src/chat/useMessages.ts)

```mermaid
stateDiagram-v2
    state "本地草稿" as Draft
    state "请求发送中" as Sending
    state "已显示用户气泡，等待角色回复" as Waiting
    state "已收起等待提示，继续查询" as Polling
    state "已显示关联的角色消息" as Shown
    [*] --> Draft
    Draft --> Sending : 提交文字或录音
    Sending --> Draft : 发送失败，保留输入
    Sending --> Waiting : 服务端返回用户消息
    Waiting --> Shown : 取到关联回复
    Waiting --> Polling : 等待提示约一分钟后到期
    Polling --> Shown : 稍后取到关联回复
```

等待提示按用户消息 ID 单独记录。聊天页可见且加载完成时，前端在有待回复消息时每轮查询结束约 1.5 秒后再查，空闲时约 5 秒。向上翻页使用独立的 `before` 游标，追踪新消息使用 `after` 游标。前端按消息 ID 合并发送响应与轮询结果，再用 `reply_to_message_id` 匹配回复。超时只收起提示，已提交的后台任务仍可完成。[轮询与消息合并](../frontend/src/chat/useMessages.ts)

## 消息提交与异步回复

下图以成功发送为例。录音需要先转写，文字直接进入保存步骤。服务端把用户消息写入聊天记录并登记回复任务，随后返回这条用户消息。正在生成的回复由后台处理。[聊天接口](../backend/src/youjian/api/chat.py) · [消息接收](../backend/src/youjian/application/messages.py) · [回复处理](../backend/src/youjian/application/replies.py)

```mermaid
sequenceDiagram
    participant UI as 聊天页
    participant API as API 与 MessageSender
    participant Data as JSONL 记录与 SQLite
    participant Worker as TurnProcessor
    participant AI as 对话图与模型服务
    UI->>API: 提交输入和本次发送的幂等键
    Note over API: 若为录音，先调用语音识别服务转写
    API->>Data: 追加用户消息，登记发送回执和回复任务
    API->>Worker: 唤醒回复队列
    API-->>UI: 201，返回已保存的用户消息
    Worker->>Data: 按发送顺序取任务，读取近期对话与记忆
    Worker->>AI: 生成回复，处理本轮媒体工具调用
    AI-->>Worker: 回复正文、可执行的媒体请求或错误
    alt 本轮包含照片或视频
        Worker->>Data: 保存本轮待发内容，登记首个视觉任务
        loop 先处理选中的视频，再处理选中的照片
            Worker->>AI: 附件处理器请求生成并校验媒体
            Worker->>Data: 写入可读媒体和独立的聊天消息
        end
        Worker->>Data: 所有视觉媒体已发布，追加文字消息或登记语音任务
    else 本轮没有视觉媒体
        Worker->>Data: 提交文字或安排语音合成，登记所需任务
    end
    UI->>API: 按 after 游标读取新增消息
    API-->>UI: 返回本轮新消息及下一游标
```

一次发送沿用同一个幂等键。连接中断后重试时，服务端用键和内容指纹查找已保存的消息。同键同内容可取回原消息，同键提交不同内容会收到冲突错误。如果选中照片或视频，后端先保存本轮配文和任务。每项媒体校验成功后生成单独的消息。最后一个视觉任务完成时，再追加文字或登记语音任务。任何一项视觉媒体失败时，聊天页显示该项错误，已发布媒体保留，该轮剩余配文与语音取消。其他用户消息仍可处理。若同轮选中语音，用户听到的是该轮回复本身，聊天页不重复展示朗读稿。[客户端重试](../frontend/src/api/client.ts) · [发送回执](../backend/src/youjian/storage/chat.py) · [后台任务](../backend/src/youjian/workers/attachments.py)

## 事件记忆与回访

记忆任务按用户发言顺序处理。某轮还在生成图片或视频时，后续发言仍可得到回复。本轮视觉媒体全部发布或返回错误后，后台从这一轮继续提取记忆，避免读到未送达的回复，或让用户后说的更正先于原话生效。

用户说「我下周三面试」后，后台任务根据发言时间和用户时区解释「下周三」，分别保存面试时间和最早跟进时间。随后若改到周五，后台任务可以更新原事件。「她记得的事」中，这类日程和两人聊定的计划都显示在「近况和约定」。用户回到聊天页时，服务端查看是否有到期事件，再把候选事件、近期对话和有效的相处偏好交给模型。如果用户之前说过「下班后让我安静会儿」，小又可以据此决定这次先不问。[记忆提取](../backend/src/youjian/agent/memory.py) · [回访判断](../backend/src/youjian/agent/visit.py)

```mermaid
sequenceDiagram
    participant UI as 聊天页
    participant API as 聊天 API
    participant Visit as VisitService
    participant Store as 聊天与记忆存储
    participant Model as VisitEvaluator 与对话模型
    UI->>API: 进入聊天，提交本次访问的幂等键
    API->>Visit: 处理本次访问
    Visit->>Store: 查找此访问的回执
    alt 已处理同一请求
        Visit-->>API: 返回原回执
    else 新访问
        Visit->>Store: 读取到期事件和近期对话
        opt 有待跟进的事件
            Visit->>Model: 结合到期事件和近期对话评估问候
            Model-->>Visit: 是否问候、问候文字、已处理的事件 ID
        end
        Visit->>Store: 核对上下文，提交回执、事件状态及可选问候
        Visit-->>API: 返回新回执
    end
    API-->>UI: 返回访问回执
    UI->>API: 读取聊天列表
    API->>Store: 按游标查询
    Store-->>API: 返回消息页
    API-->>UI: 返回本次可见的消息
```

如果用户已经聊过面试结果，模型可以把事件标为已处理并略过问候。如果用户在生成问候期间发来了新消息，服务端会重新读取上下文再作判断。问候与事件状态一并提交后，即使用户刷新页面产生了新的访问，也不会重复跟进同一件已处理的面试。[回访判断](../backend/src/youjian/agent/visit.py) · [访问提交](../backend/src/youjian/storage/chat.py)

## 后端的设计模式与依赖

| 设计方式 | 又见中的用法与取舍 |
| --- | --- |
| 依赖注入 | 应用启动时组装存储、模型客户端和后台任务。时钟与上游传输层可以替换，测试能固定面试日期、模拟模型响应。增加服务时需要在启动入口接入。[应用装配](../backend/src/youjian/main.py) |
| 装饰器 | `RequestLogging` 接受一个 ASGI 应用，也以 ASGI 的 `(scope, receive, send)` 签名对外提供服务。它包住响应发送函数，写入请求 ID，并在调用结束时记录状态和耗时。各路由保持自己的输入和返回类型。[请求日志中间件](../backend/src/youjian/api/request_logging.py) |
| 命令与注册表 | 每种媒体各有一个命令类，声明函数名、参数和所需服务。模型看到的参数 Schema 和服务端收到调用后的校验都来自这个类。分派器按名称查表并为每个调用 ID 生成回执。[工具注册表](../backend/src/youjian/agent/tools/registry.py) |
| 适配器与策略 | `ProviderFactory` 按配置地址选择对话、图像和语音适配器，业务代码通过相同的方法调用上游。视频由 `VideoJobs` 单独选择兼容接口、方舟或百炼实现，统一执行提交、查询、下载。接入一种新协议需要实现适配并补充选择规则。[模型适配](../backend/src/youjian/providers/factory.py) · [视频策略](../backend/src/youjian/providers/video.py) |
| 状态图 | 普通回复使用 LangGraph。第一个节点 `respond` 让模型生成内容或提出工具调用，第二个节点 `plan` 核对可用工具并整理回复与附件请求。只有这段流程经过对话图，记忆提取和回访分别有自己的入口。[对话图](../backend/src/youjian/agent/graph.py) |
| 持久化任务队列 | SQLite 保存待处理任务，进程内的 `asyncio.Event` 唤醒相应的消费者。重启时每条队列都会重新检查未完成任务。同一数据目录由一个进程持锁，部署时应保留整份数据目录。[任务存储](../backend/src/youjian/storage/jobs.py) · [队列消费者](../backend/src/youjian/workers/queue.py) |

### 媒体工具协议

对话模型可以调用 `send_photo`、`send_video` 和 `send_voice`。三者使用相同的函数调用格式，包含工具名、描述和 JSON Schema。照片与视频接收场景描述 `prompt` 和镜头类型 `framing`，语音接收空对象，以本轮最终正文作为合成用的朗读稿。后端逐条校验参数，按原调用 ID 返回工具结果。下例是模型收到的一条回执。[调用与回执类型](../backend/src/youjian/providers/chat.py) · [参数校验和结果组装](../backend/src/youjian/agent/tools/calls.py)

```json
{"role":"tool","tool_call_id":"call_1","content":"{\"status\":\"queued\"}"}
```

`queued` 表示请求已选入本轮媒体计划。随后，回复处理任务才把计划写入 SQLite，附件任务领取后再调用供应商。其余状态为 `invalid`（参数无效）、`unavailable`（不可用）、`duplicate`（本轮重复）和 `declined`（用户明确拒绝）。聊天页收到可读取的媒体消息后，才显示生成结果。

### 头像与自拍参考图

聊天页与设置页通过同一接口读取头像原图。默认头像是 30 帧 GIF，上传的动图也按原格式展示。模型选择镜头时，`selfie` 表示角色出镜，`scene` 表示镜头朝向眼前的景物。只有自拍照片需要头像参考，视频的两个取景方式都只生成文字提示词。[头像接口](../backend/src/youjian/api/media.py) · [工具定义](../backend/src/youjian/agent/tools/registry.py)

```mermaid
flowchart LR
    Avatar["当前头像原图"] --> UI["聊天页与设置页"]
    Avatar -->|本轮有自拍照片| Snapshot["turn_portraits 按用户消息保存快照"]
    Snapshot --> Frame["附件处理器取首帧，转为 JPEG"]
    Frame --> Photo["照片生成请求附人物参考图"]
    Scene["景物照片描述"] --> Photo
    Framing["自拍视频或景物视频描述"] --> Video["文生视频请求"]
```

回复处理器在登记自拍照片时保存一份本轮头像，重启后仍可取回。OpenAI 兼容图片适配器以 multipart 的 `image` 字段发送 JPEG，方舟图片适配器在 JSON 的 `image` 字段发送 Data URL。视频任务只使用文字，已保存远端 ID 的任务可以继续查询和下载成片。校验成功的媒体以独立消息发布。单条配文和媒体语音等成品就绪后再发，多气泡文字可以先发。最后一个视觉任务结束后，存储层清理本轮头像快照。[任务存储](../backend/src/youjian/storage/jobs.py) · [附件处理](../backend/src/youjian/workers/attachments.py) · [视频适配器](../backend/src/youjian/providers/video.py)

### SQLite 与会话文件

后端使用 SQLAlchemy Core 访问本机 SQLite。表、索引和约束集中在 `storage/schema.py`，各存储模块用表对象和表达式编写查询。连接、事务与启动迁移由数据库模块管理。路由和对话服务仍通过各自的存储接口访问数据。[数据访问模块](../backend/src/youjian/storage/) · [数据库初始化](../backend/src/youjian/storage/database.py)

消息正文按会话追加到 JSONL 文件，SQLite 记录每条消息的偏移和长度。写事务在更新消息索引和会话文件之前取得写锁。存储层先写文件，再提交索引、回执和任务。如果写完正文后进程退出，下次恢复会按已提交的位置截去多余的文件尾部。备份和恢复需要同时保留数据库和会话文件。[聊天记录读写](../backend/src/youjian/storage/transcript.py)

| 操作 | 一次写事务内完成的工作 |
| --- | --- |
| 接受用户输入 | 写入消息索引、发送回执与回复任务。录音另存媒体字节，转写写入同一条用户消息。唯一回执由会话 ID 与幂等键共同标识。 |
| 完成回复计划 | 移除回复任务，登记记忆任务。纯文字或语音回合可以直接提交。选择了照片或视频时，在 `deferred_visual_replies` 暂存配文和后续请求，登记首个视觉任务。 |
| 发布照片或视频 | 写入媒体字节及其独立消息，再登记下一项视觉任务。所有视觉媒体都已发布时，提交独立文字消息或登记语音任务。若当前任务失败，发布错误并清理剩余计划。 |
| 提交回访 | 复核对话版本和候选事件，原子提交访问回执、已处理的事件及可选问候。复核不通过时重新评估。 |

回复上下文有两种顺序。模型读取的历史按原用户消息归组，即使某条附件晚到，也跟随它所属的回合；“距上一条消息的时间”按实际提交顺序计算。`JobStore.chat_context` 从一次文件快照计算两者，并在转换为模型消息前截取最近 19 条历史记录。[回复上下文](../backend/src/youjian/storage/jobs.py)

旧库的消息列通过 Alembic 迁移。SQLAlchemy 负责生成业务查询，连接层用 SQLGlot 生成 SQLite 启用外键、设置 WAL 和开启读写事务的指令。写事务在读取待改记录前取得写锁。浏览器分段播放媒体时，后端通过 SQLite 的增量 BLOB 接口读取指定字节。

### 运行依赖

前端运行时使用 React 和 React Router，TypeScript、Vite 和 Tailwind CSS 参与构建。后端通过 FastAPI 提供同源 HTTP 接口，Pydantic 校验输入和模型输出，按服务配置使用 OpenAI 或方舟 SDK、HTTP 或 WebSocket 客户端调用上游。依赖版本见[前端清单](../frontend/package.json)与[后端清单](../backend/pyproject.toml)。请求字段、错误码和分页参数见 [OpenAPI 契约](openapi.yaml)。录音、短视频和服务未配置的验证步骤见[作业验收指南](reviewer-guide.md#3-快速验证)。

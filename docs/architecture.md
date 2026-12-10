# 又见架构

又见是一款在本机运行的单用户虚拟女友应用。用户在浏览器中和女友小又聊天。后端用同一套人设生成日常回复和回访问候，保存聊天记录、两个人的约定和媒体消息，并调用用户配置的 AI 服务。

本文采用 C4 模型。系统上下文图界定又见与外部服务的关系，容器图标明程序和数据的运行位置。组件图展开 FastAPI 后端，代码图给出其中的视频适配接口及其实现。[C4 模型的四层视图](https://c4model.com/diagrams)

## L1 · 系统上下文

```mermaid
flowchart LR
    User(["使用者<br/>人员"])
    Youjian["又见<br/>虚拟女友应用<br/>保存对话、偏好与约定"]
    Model["对话模型服务<br/>外部软件系统"]
    Media["语音、图像和视频服务<br/>外部软件系统"]
    User -->|"聊天、查看记忆、配置服务"| Youjian
    Youjian -->|"生成回复、提取记忆、评估回访"| Model
    Youjian -->|"转写录音或生成媒体"| Media
```

文字聊天、记忆提取和回访共用对话模型。录音输入使用语音识别，角色的语音、图片和视频分别使用对应服务。同一家供应商可以提供多项服务。用户再次进入聊天和后端巡检都能触发回访判断，角色会结合到期事件和近期对话决定是否问候。[服务配置](../backend/src/youjian/models/settings.py) · [回访入口](../backend/src/youjian/api/chat.py) · [回访服务](../backend/src/youjian/application/visits.py)

## L2 · 容器

C4 的容器在这里指运行应用的单元或保存数据的地方。网页在浏览器中执行，API 和后台任务在同一个 Python 进程中执行。后端使用两种本地存储，它们共享同一个数据目录。

```mermaid
flowchart TB
    User(["使用者"])
    subgraph System["又见 · 软件系统边界"]
        Web["浏览器应用<br/>React / TypeScript<br/>聊天、录音、记忆抽屉与设置"]
        API["应用后端<br/>FastAPI / Uvicorn<br/>提供网页和 API，处理对话及后台任务"]
        SQL[("本地数据库 · SQLite<br/>消息索引、任务、记忆、设置和媒体")]
        Log[("会话记录 · JSONL 文件<br/>按会话追加消息正文与转写")]
        Web -->|"同源 HTTP：取页面资源、调用 REST API、读取媒体"| API
        API -->|"SQLAlchemy Core · 事务与查询"| SQL
        API -->|"文件读写：按索引定位，顺序追加消息"| Log
    end
    AI["已配置的 AI 服务<br/>外部软件系统"]
    User -->|"使用聊天和设置页面"| Web
    API -->|"模型 API 或 WebSocket"| AI
```

| 容器 | 关键数据和边界 | 对应实现 |
| --- | --- | --- |
| 浏览器应用 | 页面调用同源 `/api/v1`。设置页可提交新密钥，读取设置时仅取得密钥配置状态。 | [应用入口](../frontend/src/main.tsx) · [API 客户端](../frontend/src/api/client.ts) |
| 应用后端 | 同一服务提供 `/`、`/settings`、静态资源和 API。每份数据目录有一把运行锁，持锁进程负责消费该目录的待办任务。 | [应用组装与路由](../backend/src/youjian/main.py) |
| 本地数据库 | `youjian.sqlite3` 保存会话、消息位置索引、发送与访问回执、任务、角色与服务设置、结构化记忆。媒体字节和自定义头像以 BLOB 保存。自拍照片会按用户消息保存本轮头像快照。 | [SQLAlchemy 表定义](../backend/src/youjian/storage/schema.py) · [记忆表](../backend/src/youjian/storage/memories.py) |
| 会话记录 | `conversations/<会话 ID>/messages.jsonl` 保存原始消息，包括文本、录音转写和媒体引用。SQLite 记录每条消息的文件位置及长度。启动时按已提交的位置恢复文件边界。 | [记录格式、读写与恢复](../backend/src/youjian/storage/transcript.py) |

## L3 · FastAPI 后端的组件

HTTP 路由接收用户输入，后台协程从 SQLite 读取任务，生成回复并登记后续工作。下图选取一条带视频附件的消息所涉及的组件。设置、回访和服务测试使用同一后端进程。

```mermaid
flowchart TB
    subgraph App["应用后端 · Python 进程"]
        HTTP["消息接口<br/>api.chat"]
        Chat["接收文字或录音<br/>MessageSender"]
        Turn["回复处理<br/>TurnProcessor"]
        Agent["生成回复与媒体计划<br/>ConversationGraph"]
        Stores["消息和任务存储<br/>ChatStore / JobStore"]
        Media["附件处理<br/>Attachments"]
        Video["视频任务与协议适配<br/>VideoJobs"]
        HTTP -->|"提交用户输入"| Chat
        Chat -->|"保存消息，登记任务"| Stores
        HTTP -->|"唤醒回复协程"| Turn
        Turn -->|"提交本轮上下文"| Agent
        Turn -->|"登记视觉媒体任务与待发回复"| Stores
        Media -->|"逐项发布媒体后放行文字或语音"| Stores
        Media -->|"生成视频"| Video
    end
    Agent -->|"通过适配器调用模型"| LLM["对话模型服务"]
    Video -->|"提交、轮询、下载"| V["视频生成服务"]
```

| 组件职责 | 实现 |
| --- | --- |
| 应用装配 | `main._services` 创建数据库、各数据访问对象、供应商适配器和后台协程，并将 HTTP 路由需要的服务放入 `AppServices`。[应用组装](../backend/src/youjian/main.py) · [路由依赖](../backend/src/youjian/api/dependencies.py) |
| 用例服务 | `application/messages.py` 处理一次发送及转写，`replies.py` 将模型计划提交给任务存储，`visits.py` 处理进入聊天时的问候。三者共享注入的时钟，分别掌握自己的提交时机。[应用服务](../backend/src/youjian/application/) |
| 对话、记忆与回访 | `ConversationGraph` 用 LangGraph 的 `respond → plan` 两个节点生成本轮回复和媒体计划。`MemoryExtractor` 负责从已完成的对话提取记忆，`VisitEvaluator` 负责判断到期事件是否适合问候。[对话图](../backend/src/youjian/agent/graph.py) · [记忆提取](../backend/src/youjian/agent/memory.py) · [回访判断](../backend/src/youjian/agent/visit.py) |
| 后台任务 | `JobStore` 记录待处理任务。`WorkLane` 唤醒进程内协程。回复和记忆各有一条处理队列，语音、图片、视频按类型分开消费。[回复处理](../backend/src/youjian/application/replies.py) · [后台处理](../backend/src/youjian/workers/attachments.py) · [任务存储](../backend/src/youjian/storage/jobs.py) |
| 供应商适配 | 对话、语音和图像由 `ProviderFactory` 按配置地址分派。视频组件使用自己的任务接口，设置页通过 `ServiceChecks` 检查所选服务。[模型适配入口](../backend/src/youjian/providers/factory.py) · [服务测试](../backend/src/youjian/application/checks.py) |
| 模型协议 | `agent/tools` 注册并分派媒体命令。`agent/structured.py` 从类型生成工具参数和模型结果的 Schema。适配器把 JSON Schema 交给同一次 SDK 调用，结果返回后由用例检查业务约束。[模型与工具协议](model-protocol.md) |

## L4 · 视频生成组件的代码

视频适配器只提交文字描述。供应商接受请求后先返回远端任务 ID，成片稍后才能读取。`VideoJobs` 统一管理提交、轮询和下载。每种适配器把供应商的任务状态和下载方式转换成本项目的表示。图中的虚线空心三角表示类的方法签名满足 Python 的 `Protocol`。

```mermaid
classDiagram
    class VideoJobs {
        +submit(config, prompt) str
        +finish(config, remote_id) MediaContent
        -_backend(endpoint) VideoBackend
    }
    class VideoBackend {
        <<Protocol>>
        +submit(endpoint, prompt) str
        +poll(endpoint, remote_id) VideoStatus
        +download(endpoint, remote_id, status) bytes
    }
    class VideoStatus {
        +bool ready
        +Optional~str~ media_url
    }
    class CompatibleVideo
    class ArkVideo
    class DashScopeVideo
    VideoJobs ..> VideoBackend : 按端点选择并调用
    VideoBackend ..> VideoStatus : 返回轮询状态
    CompatibleVideo ..|> VideoBackend
    ArkVideo ..|> VideoBackend
    DashScopeVideo ..|> VideoBackend
```

| 实现 | 对接的协议 | 获取成片的方式 |
| --- | --- | --- |
| `CompatibleVideo` | OpenAI 兼容视频接口 | 按任务 ID 从内容接口下载 |
| `ArkVideo` | 方舟 SDK 的内容生成任务 | 从成功结果取视频 URL，再下载 |
| `DashScopeVideo` | 阿里云百炼异步视频接口 | 从成功结果取视频 URL，再下载 |

`VideoStatus.media_url` 是可选字段，兼容接口只需任务 ID 即可下载。`Attachments` 位于组件外，它负责通过 `JobStore` 记下远端任务 ID 和服务地址，使同一地址上的已保存任务能在重启后继续查询。[视频组件源码](../backend/src/youjian/providers/video.py) · [附件处理](../backend/src/youjian/workers/attachments.py) · [任务持久化](../backend/src/youjian/storage/jobs.py)

## 部署视图 · 本机启动

```mermaid
flowchart LR
    subgraph Host["用户的电脑"]
        Build["构建阶段<br/>npm / TypeScript / Vite"]
        Dist["构建产物<br/>frontend/dist"]
        Browser["浏览器<br/>运行 React 应用"]
        Server["服务进程<br/>Uvicorn / FastAPI"]
        Data[("数据目录<br/>默认 backend/data")]
        Build -->|"生成"| Dist
        Server -->|"读取并提供网页与资源"| Dist
        Browser -->|"HTTP · 默认 127.0.0.1:8765"| Server
        Server -->|"持有运行锁，读写数据"| Data
    end
    Remote["配置的 AI 服务端点"]
    Server -->|"使用后端服务配置发起请求"| Remote
```

`./start.sh` 先构建前端，然后启动监听回环地址的 Uvicorn 进程。`YOUJIAN_PORT` 可调整端口，`YOUJIAN_DATA_DIR` 可指定一份独立数据目录。需要前端热更新时，Vite 开发服务器可将 `/api` 请求代理至本机 8000 端口的后端。[启动脚本](../start.sh) · [后端配置](../backend/src/youjian/main.py) · [Vite 代理配置](../frontend/vite.config.ts)

安装、首次配置和使用方法见[中文 README](../README.md)。前后端协作、设计模式与业务流程见[设计说明](design.md)。接口字段与分页约定见[OpenAPI 契约](openapi.yaml)。

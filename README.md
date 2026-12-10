# 又见 · 虚拟女友

又见是一款在本机运行的虚拟女友应用。默认女友叫小又，27 岁，做视觉设计。你可以发文字或录音跟她说说今天的事。她也会聊自己的日常，在合适的时候回语音、分享照片或发一段短视频。你们的聊天记录，以及她记住的称呼、喜好和约定，都保存在本机。

**作业验收从这里开始**。[验收指南](docs/reviewer-guide.md)包含启动步骤、五项服务的推荐模型、可直接发送的测试消息与 17 轮手工剧本。项目的 [已实现功能](docs/reviewer-guide.md#4-已实现与交付范围) 和 [后续优化](docs/reviewer-guide.md#5-后续优化) 也可以直接查看。

比如，你跟她说「周五晚上我听完那张专辑，你来猜我最喜欢哪首」，后来又改约周六。小又可以在「她记得的事」里更新这次约定。到了适合跟进的时间，你再打开聊天，她可能问一句「我猜是最后那首。猜中了吗？」如果你已经说过答案，她可以略过这次问候。

```mermaid
flowchart TD
    A["你约小又猜歌，后来改到周六"] --> B["小又回复，后台更新这次约定"]
    B --> C["用户可在「她记得的事」查看新日期"]
    B --> D["到了跟进时间，用户再次打开聊天"]
    D --> E{"最近聊过最喜欢哪首歌了吗？"}
    E -->|"聊过了"| F["可跳过这次问候"]
    E -->|"还没聊过"| G["小又判断此刻适不适合问一句"]
```

## 在本机启动

准备 Node.js 22 LTS、npm 和 uv，后端使用 Python 3.11 或更高版本。在仓库根目录运行：

```sh
./start.sh
```

脚本按锁文件准备依赖，构建前端，然后由 FastAPI 在同一个端口提供网页和 API。打开[聊天页](http://127.0.0.1:8765/)，按 Ctrl+C 可停止本次启动的服务。已有实例在该地址运行时，再次执行会显示它的地址。需要换端口时可用 `YOUJIAN_PORT=9000 ./start.sh`。同一份数据目录同时运行一个实例。

在项目根目录的 `.env` 设置两轮长期记忆提取之间的最短间隔，单位为秒。首次检出项目时，可复制 `.env.example` 为 `.env`，再填写需要的秒数。

```dotenv
YOUJIAN_MEMORY_INTERVAL_SECONDS=30
```

默认值 `0` 表示每轮回复后即可提取。设为 `30` 时，服务启动后的首个待处理回合可以立即提取，后续回合按聊天顺序处理，两次提取的开始时间至少相隔 30 秒。等待期间聊天照常回复，关停时排队的回合会在下次启动后接着处理。编辑后重启 `./start.sh` 生效，终端已导出的同名变量优先。

首次使用时五项 AI 服务均为空。在「设置 → AI 服务 → 对话模型」填写 API 根地址、已开通的模型 ID 和 API Key，保存后可点击「测试」检查连接。测试会向供应商发送实际请求，图片和视频生成可能产生费用。

对话模型需支持 OpenAI 风格的函数调用和严格 JSON Schema。设置页的对话测试检查普通文字回复。要验收结构化能力，可在聊天里告诉小又一项新偏好，再打开「她记得的事」查看提取结果。系统日志的 `response_schema` 字段记录该次请求使用的 Schema 名称。[模型与工具协议](docs/model-protocol.md)

| 使用场景 | 所需服务与设置 |
| --- | --- |
| 文字聊天、提取记忆、回访问候 | 配置对话模型即可 |
| 用户发送录音 | 另行配置语音识别，用于生成转写 |
| 角色发送语音 | 配置语音合成，在「聊天偏好」中开启「语音回复」 |
| 角色分享照片 | 配置图像生成 |
| 角色分享短视频 | 配置视频生成，在「聊天偏好」中开启「视频发送」 |

开启「语音回复」后，小又可以按对话选择语音。单条语音回复直接显示播放气泡，多气泡回复也可以附上一段语音。用户发来的录音可播放、可查看转写。对话模型接收转写文本。图片和视频服务卡上的测试结果只表示供应商接受了生成请求，成品以聊天页收到的媒体为准。

## 配置与使用

每项服务使用同一组配置字段，后端根据地址选择接口。对话、图片和视频使用方舟官方地址时会调用方舟 Python SDK。通过 OpenSpeech 合成语音时，使用该接口支持的模型 ID 和对应语音项目的凭据。

使用方舟语音合成时，在「语音合成」中填写 API 根地址 `https://ark.cn-beijing.volces.com/api/v3` 和已开通的文生音频模型 ID 或接入点 ID。保存后点「试听」确认音频可以播放。后端调用 `POST /api/v3/contents/generations` 合成语音。[方舟音频生成 API](https://console.volcengine.com/ark/region:cn-beijing/docs/generate-audio-api)

用豆包语音识别 2.0 转写录音时，在「语音识别」中填写 `https://openspeech.bytedance.com`、已开通的资源 ID（例如小时版 `volc.seedasr.sauc.duration`）和豆包语音控制台的 API Key。[豆包语音一句话识别](https://docs.volcengine.com/docs/doubao-voice/unidirectional-streaming-automatic-speech-recognition-websocket?lang=zh)

OpenAI 兼容服务使用以下调用路径。

| 设置项 | 调用路径 | 用途 |
| --- | --- | --- |
| 对话模型 | `chat/completions` | 人物对话、记忆提取、媒体分享与事件跟进 |
| 语音识别 | `audio/transcriptions` | 将用户录音转为文字 |
| 语音合成 | `audio/speech` | 合成语音回复与试听片段 |
| 图像生成 | `images/generations` | 获取角色分享的照片 |
| 视频生成 | `videos`、`videos/{id}`、`videos/{id}/content` | 提交生成任务、查询结果并读取视频 |

使用百炼 Wan 时，在视频服务一栏填写对应地域工作空间的原生 API 根地址（以 `/api/v1` 结尾）和已开通的文生视频模型。后端会通过异步任务接口提交、轮询和取回视频。具体地址与模型见[阿里云文生视频调用说明](https://help.aliyun.com/en/model-studio/text-to-video-guide)。

在「角色设定」里可以改小又的名字、点击头像上传照片，或写一段两个人习惯怎样说话的示例。「语音回复」与「视频发送」默认关闭。开启并配好服务后，她会根据你们聊到的内容决定是否发语音或短视频。想换个称呼或改约时间，直接在聊天里告诉她即可。

聊天页和设置页播放原始头像动图。自拍照片可用头像的首帧作人物参考，已排队的自拍照片沿用当时的头像。**交付版视频使用文生视频，只向供应商提交文字描述。** 可以拍窗外的雨等日常景物，也可以按文字描述生成人物，视频中的人脸不保证与头像一致。

本机进程可从 `YOUJIAN_ARK_API_KEY` 读取方舟凭据，供使用方舟官方 HTTPS 地址的对话、语音合成、图片和视频服务共用。单独填写的 API Key 优先，环境变量提供的密钥只在内存中使用。OpenSpeech 和 OpenAI 兼容服务填写各自的凭据。

本机数据默认保存在 `backend/data/`。用 `YOUJIAN_DATA_DIR` 可为另一次演示指定独立目录。服务配置由后端读写，设置接口只返回密钥配置状态。

### 本地数据

- 每个会话的原始消息和转写按提交顺序追加到本地 JSONL。SQLite 保存提交位置和任务索引，UUID 用于引用和去重，递增序号用于前后翻页。接受用户消息和登记待处理回复在同一事务完成，重启后可以继续处理。
- 生成回复时，对话模型读取本轮输入和最多 19 条近期对话记录。后台任务提取事实、偏好和事件。例如，用户说“搬到上海了”，角色可以更新当前住址，原始聊天记录仍可翻阅。每条日程分别记录发生时间、最早跟进时间和状态。重新进入聊天和后端巡检都可以触发到期事件判断。判断参考最近最多 6 条对话，发送问候时保存相应事件的跟进标记。
- 媒体由后台任务生成并关联到原用户消息。照片和视频同轮生成时先发布视频，再发布照片。单条配文或媒体语音等成品就绪后发送，多气泡文字可以先发。若生成失败，聊天里显示该项错误，已发出的媒体仍可查看。媒体文件内容保存在 SQLite 中，浏览器通过同源 API 按字节范围读取。重启后，已保存任务 ID 且服务地址未变的视频会继续查询原任务。如果在供应商接单与本地保存 ID 之间中断，供应商可能再次收到生成请求。

## 开发与联调

### 系统日志

启动后的诊断事件同时输出到终端和数据目录下的 `logs/system.log`。每行依次显示 UTC 时间、级别、日志器、事件名和关键字段。`INFO` 表示正常执行，`WARNING` 和 `ERROR` 用于查看失败和异常，`DEBUG` 会补充巡检跳过等细节。默认级别为 `INFO`，可在 `.env` 中设置 `YOUJIAN_LOG_LEVEL=DEBUG`。日志达到约 5 MiB 时轮换，保留 3 份旧文件。可在仓库根目录实时查看默认实例的日志。

```sh
tail -f backend/data/logs/system.log
```

定位一次发送时，先用 API 响应头中的 `X-Request-ID` 查找 `chat.send.accepted` 事件，再用其中的 `message_id` 查询后台工作。模型调用、工具选择、气泡发送、记忆提取和媒体任务都沿用这个消息 ID，重启后继续处理的任务也可据此查找。请求在消息入库前失败时，使用请求 ID 查看失败原因。

```sh
rg -F '<请求 ID>' backend/data/logs/system.log*
rg -F '<消息 ID>' backend/data/logs/system.log*
```

| 事件 | 可用于判断 |
| --- | --- |
| `system.ready`、`system.stopped`、`storage.work_recovered` | 数据库初始化、后台协程启动、重启时待恢复的任务数量和正常退出 |
| `provider.call.*`、`agent.tool.decided` | 调用了哪项服务、使用哪个适配器、耗时和错误码，以及工具请求是否被选入本轮计划 |
| `job.reply.completed`、`job.reply.bubble.published` | 本轮已安排的回复，后台气泡的发布顺序，以及是否在等视觉媒体 |
| `job.video.submission_saved`、`job.video.resumed`、`provider.video.*` | 视频任务何时提交或恢复、轮询次数，以及成片下载和文件校验是否成功 |
| `job.reply.*`、`job.memory.*`、`job.media.*` | 任务起止时间和处理结果。视觉任务结束时，`visual_reply` 记录同轮配文的状态。`waiting_for_visual` 表示还在等另一项媒体，`released` 表示可以发送正文或语音，`cancelled` 表示该轮后续发送已取消。 |
| `proactive.worker.started`、`proactive.committed` | 主动消息巡检启动及实际发出的问候类型 |
| `visit.committed`、`proactive.scan.skipped` | 回访结果和跳过巡检的原因。`outcome=no_greeting` 表示这次访问正常完成，未发送问候 |
| `memory.extraction.*`、`worker.retry` | 记忆提取失败或丢弃无效结果，以及后台重试 |

应用日志只记录诊断字段。消息正文、录音、提示词、工具参数、服务地址和 API Key 不写入该文件。若使用 `YOUJIAN_DATA_DIR`，日志位于指定目录的 `logs/` 下。

浏览器端的轮询、时区同步、头像加载和音频时长读取异常可在开发者工具的控制台查看，用 `[youjian]` 筛选。连续轮询失败只提示一次，连接恢复后重新计数。

### 开发命令

需要前端热更新时，在 8000 端口空闲的情况下用 `YOUJIAN_PORT=8000 ./start.sh` 启动后端，再从仓库根目录运行 `npm --prefix frontend run dev`。Vite 会把开发页面的 API 请求转发给 8000 端口。

在 `backend/` 下执行 `uv run --locked pytest` 运行回归测试。测试使用独立数据目录和本地供应商响应样例。

| 位置 | 用途 |
| --- | --- |
| `frontend/src/chat/`、`settings/`、`shared/` | 聊天与录音、设置表单、两页共用的播放和诊断代码 |
| `backend/src/youjian/api/` | REST 路由与请求校验 |
| `backend/src/youjian/application/` | 接受消息、处理回复、提交回访问候、检查已配置的服务 |
| `backend/src/youjian/agent/` | 对话图、结构化模型输出，以及 `tools/` 下的媒体命令和回执 |
| `backend/src/youjian/models/` | 消息、记忆、服务配置与公开响应的数据类型 |
| `backend/src/youjian/workers/` | 消费后台队列，生成附件和提取记忆 |
| `backend/src/youjian/providers/` | 对话、语音、图像与视频供应商适配 |
| `backend/src/youjian/storage/` | JSONL 会话记录、SQLAlchemy Core 表定义和 SQLite 数据访问 |
| `backend/tests/` | 后端回归测试 |

## 项目文档

| 文档 | 内容 |
| --- | --- |
| [系统架构](docs/architecture.md) | C4 系统上下文、容器、后端组件和视频适配器代码结构 |
| [前后端设计](docs/design.md) | 页面状态、消息收发、记忆回访、模块依赖与设计模式 |
| [模型与工具协议](docs/model-protocol.md) | 媒体工具的请求与回执、结构化结果的字段、错误处理及验收方法 |
| [OpenAPI 契约](docs/openapi.yaml) | 请求字段、上传限制、错误码和分页规则 |
| [聊天联调流程](docs/chat-flows.md) | 打开聊天、发送录音、主动问候及服务失败时的界面行为 |
| [语音实测](docs/voice-e2e.md) · [图片与视频实测](docs/media-e2e.md) | 本机联调记录、模型设置和成品验证步骤 |
| [17 轮手工测试](docs/virtual-girlfriend-manual-scenario.md) | 一段包含上下文、称呼更正、事件改期和回访的完整对话 |

最初的界面方案保存在[前端规格](docs/youjian_frontend_spec.md)和 [HTML 原型](docs/youjian.html)中。当前设置字段与开关行为以接口契约和联调流程为准。

# 又见

又见是一个在浏览器里使用的一对一陪伴聊天应用。用户可以发文字或录音，与角色分享近况。点「她记得的事」可以看到角色记住了什么。如果用户之前说过周三要面试，面试过后再打开聊天，角色会主动问结果。

## 在本机启动

准备 Node.js 22 LTS、npm、Python 3.11 或更高版本，以及 uv。在仓库根目录执行以下命令。前两行安装并构建前端，FastAPI 将在同一个端口提供网页和 API。

```sh
npm --prefix frontend ci
npm --prefix frontend run build
cd backend
uv sync --locked
uv run --locked uvicorn youjian.main:app --app-dir src --host 127.0.0.1 --port 8000
```

打开[聊天页](http://127.0.0.1:8000/)，进入右上角的「设置」→「AI 服务」。先填写对话模型的接口地址、模型名和 API Key，保存并测试，即可开始文字聊天。录音输入需配置语音识别，收听角色语音需配置语音合成，图片和短视频分别使用各自的生成服务。点击图片或视频服务的「测试」会提交真实请求，供应商可能计费。

## 配置与使用

服务地址填写对应供应商的 **OpenAI 兼容 API 根地址**，例如 `https://api.openai.com/v1`。模型名称和音色取供应商支持的值。后端从该根地址访问下列相对路径。

| 设置项 | 调用路径 | 用途 |
| --- | --- | --- |
| 对话模型 | `chat/completions` | 人物对话、记忆提取、媒体分享与事件跟进 |
| 语音识别 | `audio/transcriptions` | 将用户录音转为文字 |
| 语音合成 | `audio/speech` | 合成语音回复与试听片段 |
| 图像生成 | `images/generations` | 获取角色分享的照片 |
| 视频生成 | `videos`、`videos/{id}`、`videos/{id}/content`，或阿里云百炼 Wan 接口 | 提交生成任务、查询结果并读取视频 |

使用百炼 Wan 时，在视频服务一栏填写对应地域工作空间的原生 API 根地址（以 `/api/v1` 结尾）和已开通的文生视频模型。后端会通过异步任务接口提交、轮询和取回视频。具体地址与模型见[阿里云文生视频调用说明](https://help.aliyun.com/en/model-studio/text-to-video-guide)。

三个设置分区分别管理回复方式和音色、五类服务、角色设定。在角色设定里点击头像可以上传图片。在「她记得的事」里可以查看偏好、事实和日程。要改期或更正事实，直接在聊天里告诉角色。

本机数据默认保存在 `backend/data/`。用 `YOUJIAN_DATA_DIR` 可为另一次演示指定独立目录。服务配置由后端读写，设置接口只返回密钥配置状态。

### 数据如何保留

- 消息在 SQLite 中按提交顺序追加。UUID 用于引用和去重，递增序号用于前后翻页。接受用户消息和登记待处理回复在同一事务完成，重启后可以继续处理。
- 当前记忆按主题更新。例如“搬到上海”覆盖当前住址，原始聊天记录仍可翻阅。日程单独保存日期和跟进状态，改期会更新同一事件。问候与已跟进标记一起提交。
- 较慢的语音、图片和视频通过独立任务生成，完成后关联到原用户消息。媒体二进制保存在数据库中，浏览器通过同源 API 按字节范围读取。已保存供应商任务 ID 的视频会在重启后继续查询。若在供应商接单和本地保存 ID 之间中断，上游可能再次收到生成请求。

## 开发与联调

后端运行在 8000 端口时，另开终端从仓库根目录执行 `npm --prefix frontend run dev`，Vite 会将 API 请求转发给 FastAPI。

在 `backend/` 下执行 `uv run --locked pytest` 运行回归测试。测试使用独立数据目录和本地供应商响应样例。

| 位置 | 用途 |
| --- | --- |
| `frontend/src/` | React 聊天、设置页、消息状态与录音 |
| `backend/src/youjian/api/` | REST 路由与请求校验 |
| `backend/src/youjian/agent/` | 角色回复、记忆更新与主动跟进 |
| `backend/src/youjian/providers/` | 对话、语音、图像与视频供应商适配 |
| `backend/src/youjian/storage/` | SQLite 持久化与媒体读写 |
| `backend/tests/` | 后端回归测试 |

接口字段、上传限制、错误码和分页规则见 [OpenAPI 契约](docs/openapi.yaml)。打开聊天、发送录音、主动问候以及服务降级的时序见[联调流程](docs/chat-flows.md)。界面以 [Gemini 规格](docs/youjian_frontend_spec.md)和[原始 HTML 原型](docs/youjian.html)为准。

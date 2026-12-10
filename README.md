# 又见

又见是一个一对一陪伴聊天 Web 应用。用户提过下周三面试，再次打开聊天时，角色可以主动问起面试结果。

当前交付为项目骨架和 **v0.1.0 接口契约**。前端可以按契约制作模拟数据。FastAPI 入口已建立，业务路由、数据库和模型调用将在后端开发阶段接入。

## 前后端联调

- [OpenAPI 契约](docs/openapi.yaml)定义 API 前缀、请求、响应、媒体格式、错误和示例。
- [聊天流程](docs/chat-flows.md)给出从打开页面到收到回复的调用顺序，以及改期、断网重试和视频失败时的界面行为。

| 目录 | 用途 |
| --- | --- |
| `frontend/` | Gemini 负责的聊天前端 |
| `backend/src/youjian/api/` | REST 路由和输入输出结构 |
| `backend/src/youjian/agent/` | LangGraph 对话流程、人设、记忆和事件跟进 |
| `backend/src/youjian/providers/` | 五类 AI 服务的协议适配 |
| `backend/src/youjian/storage/` | 持久化消息、记忆、事件、设置和媒体 |
| `backend/tests/` | 后端测试 |
| `backend/data/` | 本地运行数据，Git 忽略此处生成的内容 |
| `docs/` | 产品前后端共用的接口契约和场景说明 |

## 启动后端骨架

从仓库根目录执行，环境需要 uv 和 Python 3.11 或更高版本。

```sh
cd backend
uv sync --locked
uv run --locked uvicorn youjian.main:app --app-dir src --host 127.0.0.1 --port 8000
```

FastAPI 在本机 8000 端口提供框架自带的文档页 `/docs`，其中显示当前已经注册的路由。本阶段完整的设计契约见仓库中的 [docs/openapi.yaml](docs/openapi.yaml)。前端目录已预留，启动命令随前端实现补充。

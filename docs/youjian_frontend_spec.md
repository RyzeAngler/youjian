# 「又见 (Youjian)」前端开发规格文档

> 本文保留初版界面方案。现行版本使用「语音回复」和「视频发送」两个独立开关。开启语音后，小又每轮可选择文字或语音。当前页面行为及验收步骤见[聊天联调流程](chat-flows.md)。

本文档面向前端工程实现，严格对齐同仓 `openapi.yaml`（Base URL: `/api/v1`）与已确认的视觉原型（方案 A · 静谧月光）。所有界面保持极简克制，**不展示任何多余的备注说明、操作引导文案或演示快进按钮**。

## 1. 技术栈与构建约定

| 项目 | 选型 | 说明 |
| :--- | :--- | :--- |
| 框架 | Vite + React 18 + TypeScript | 纯 SPA，构建后产出 `dist/` 由 FastAPI 同源托管 |
| 样式 | Tailwind CSS 3.4 | 使用下方定义的 CSS 变量 Token，保持轻量 |
| 路由 | `react-router-dom`（或极简状态路由） | 仅 2 个页面：`/`（聊天页）、`/settings`（设置页） |
| 图标 | `lucide-react` | 统一线条风格（`heart`、`settings`、`mic`、`arrow-up`、`camera` 等） |
| 录音 | 浏览器原生 `MediaRecorder` | 输出 `audio/webm` / `audio/mp4` / `audio/ogg` / `audio/wav`，单次限制 `<= 20 MiB` |
| 网络 | 原生 `fetch` 封装 | 同源请求 `/api/v1/*`，无需处理 CORS |

## 2. 视觉规范（方案 A · 静谧月光）

```css
:root {
  --font-sans: 'Inter', -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --bg-app: #f5f5f7;
  --bg-surface: #ffffff;
  --bg-subtle: #f2f2f5;
  --bg-header: rgba(255, 255, 255, 0.86);
  --border: rgba(0, 0, 0, 0.08);
  --border-strong: rgba(0, 0, 0, 0.14);
  --text-primary: #1d1d1f;
  --text-secondary: #6e6e73;
  --text-muted: #98989f;
  --accent: #0071e3;
  --accent-hover: #0062c4;
  --accent-soft: rgba(0, 113, 227, 0.09);
  --bubble-user-bg: #0071e3;
  --bubble-user-text: #ffffff;
  --bubble-ai-bg: #ffffff;
  --bubble-ai-text: #1d1d1f;
  --bubble-ai-border: rgba(0, 0, 0, 0.07);
  --error-bg: #fff5f5;
  --error-border: #fecaca;
  --error-text: #b91c1c;
  --ok-bg: #ecfdf5;
  --ok-text: #047857;
  --warn-bg: #fffbeb;
  --warn-text: #b45309;
}
```

- **排版与间距**：顶部栏固定 `h-16` 毛玻璃（`backdrop-filter: blur(16px)`）；聊天主区域居中 `max-w-2xl`；设置页内容区居中 `max-w-4xl`。
- **圆角**：消息气泡 `18px`（发送方右上角 `4px`，接收方左上角 `4px`）；卡片 `16px`；输入框与按钮 `12px`~`16px`；录音/发送按钮正圆 `rounded-full`。
- **克制原则**：页面不写任何长段解释文字、提示横幅、本地存储声明或测试快捷按钮。

## 3. 页面结构与交互规格

### 3.1 聊天页（`/`）

1. **顶部栏**
   - 左侧：角色头像（`36x36` 圆形，带在线绿点）、角色名字（来自 `GET /conversations` 或 `GET /settings` 的 `persona.name`）、单行状态（`在线` / `正在输入...`）。
   - 右侧：仅两个按钮——**「她记得的事」**（打开右侧抽屉）和**「设置」**（跳转到 `/settings`）。
2. **消息流**
   - 向上滚动触顶且 `has_more === true` 时，使用 `older_cursor` 加载更早历史并保持滚动锚点不跳动。
   - 每条消息按 `Message.parts` 顺序渲染，支持 5 种 `part.type`：
     - `text`：普通文字气泡。
     - `audio`：语音条（播放/暂停按钮 + 波形动画 + 时长），直接以 `part.media.url` 作为 `<audio>` 的 `src`（后端支持 `Range` 206）。
     - **用户语音消息特殊规则（对齐 OpenAPI）**：用户发送录音后，消息同时含 `audio` 和 `text` 两个 part；气泡默认仅展示语音条，下方提供一个极简的 `查看转写` 按钮，点击展开显示 `text` 内容。
     - **角色仅语音模式**：当消息同时含 `audio` 和 `text` 且 `reply_mode === "audio"` 时，默认展示语音条 + `转文字` 按钮。
     - `image`：圆角图片卡片（最大宽 `300px`），点击打开全屏 Lightbox 预览。
     - `video`：圆角内嵌 `<video controls playsInline>` 播放器，直接使用 `part.media.url`。
     - `error`：浅红报错卡片展示 `part.error.message`；当 `part.error.service` 存在时，附带 `去设置` 链接直达 `/settings?tab=services`。
3. **底部输入栏**
   - 左侧：麦克风按钮（点击开始录音，显示紧凑录音时长条和 `取消` 按钮，再次点击结束并发送；支持 `reply_mode` 任意模式下录音）。
   - 中间：自适应高度文本输入框（`Enter` 发送，`Shift+Enter` 换行）。
   - 右侧：圆形发送按钮。
4. **「她记得的事」右侧抽屉**
   - 点击顶部「她记得的事」滑出（宽 `max-w-sm`），打开时调用 `GET /api/v1/memories`。
   - 只读列表，按接口返回的 `updated_at` 倒序渲染每张卡片：分类标签（`preference` → 偏好、`fact` → 事实、`event` → 日程）、更新时间、`fact` 正文。

### 3.2 设置页（`/settings`）

顶部栏左侧放「返回」按钮回到 `/`，右侧放极简品牌字样「又见」。主体采用 **左侧 3 项导航 + 右侧配置卡片** 布局（移动端自动折叠为顶部横向标签）：

1. **聊天偏好**
   - **回复方式**：三选一按钮组（`仅文字` = `text`、`仅语音` = `audio`、`文字和语音` = `both`），切换即触发 `PATCH /api/v1/settings`。
   - **角色音色**：`voice_id` 输入框 + `试听` 按钮。点击 `试听` 先保存当前 `voice_id`（如有变更），再调用 `POST /api/v1/settings/services/tts/checks`，拿到 `sample_audio.url` 后直接播放。
   - **用户时区**：IANA 时区下拉框，默认读取 `Intl.DateTimeFormat().resolvedOptions().timeZone`；首次进入应用若后端仍为默认值且与浏览器不同，可静默 `PATCH` 同步。
2. **AI 服务**
   - 固定展示 5 张独立卡片：`对话模型 (llm)`、`语音识别 (stt)`、`语音合成 (tts)`、`图像生成 (image)`、`视频生成 (video)`。
   - 每张卡片包含：
     - 标题 + 状态胶囊（`has_api_key === true` 显示 `已配置`，否则 `未配置`） + 右上角 `测试` 按钮。
     - `接口地址 (base_url)` 与 `模型名 (model)` 输入框（失焦或点击保存时 `PATCH`）。
     - **API Key 脱敏区**：`has_api_key === true` 且非编辑态时，仅显示「已配置」+ `替换` / `清除` 按钮（点击 `清除` 发 `{ services: { [k]: { api_key: null } } }`）；未配置或点击 `替换` 时显示密码输入框 + `保存` 按钮。
     - 单卡测试反馈条：调用 `POST /api/v1/settings/services/{service}/checks`，成功展示绿色提示（TTS 同步提供试听播放），失败展示接口返回的 `error.message`。
3. **角色设定**
   - **统一头像入口 + 名字**：保留唯一头像圆形预览图，悬停出现相机图标，点击触发本地图片选择上传；**不提供头像 URL 输入框，不设置独立的外貌描述与参考图卡片**。右侧紧邻 `名字` 输入框。
   - **人物设定**：多行文本框，绑定 `persona.description`。
   - **说话风格与示例**：动态列表渲染 `persona.dialogue_examples`（每项含 `user` 与 `assistant` 两个输入框），支持 `+ 添加` 和删除单条。
   - 底部 `保存` 按钮提交 `PATCH /api/v1/settings`。

## 4. 接口联调与状态管理契约

| 场景 | 接口与方法 | 前端处理要点 |
| :--- | :--- | :--- |
| 应用启动初始化 | `GET /api/v1/conversations` → `GET /api/v1/settings` → `POST /api/v1/conversations/{id}/visits` → `GET /api/v1/conversations/{id}/messages` | 取首个 `conversation.id`；`visits` 必须带一次性 `Idempotency-Key: crypto.randomUUID()`，避免刷新或严格模式双调用产生重复问候 |
| 发送文字消息 | `POST /api/v1/conversations/{id}/messages` (`application/json`) | 每次发送生成唯一 `Idempotency-Key`；断网超时重试必须复用同一个 Key；遇到 `409` 时短暂延迟后以原 Key 重试或提示 |
| 发送语音消息 | `POST /api/v1/conversations/{id}/messages` (`multipart/form-data`, 字段 `audio`) | 上传前校验文件 `<= 20 MiB`；若返回 `503`/`502`（如 STT 未配置或识别失败），前端不插入伪造气泡，直接 Toast 展示 `error.message` |
| 轮询新增回复与异步媒体 | `GET /api/v1/conversations/{id}/messages?after={newer_cursor}` | 发送成功后启动短轮询（如 `1.5s` 间隔，收到回复后降频或停止）；按 `message.id` 去重合并；若 `has_more === true` 立即用新的 `newer_cursor` 追平 |
| 加载更早消息 | `GET /api/v1/conversations/{id}/messages?before={older_cursor}` | 仅更新 `older_cursor`，**切勿覆盖用于轮询新增的 `newer_cursor`** |
| 读取记忆 | `GET /api/v1/memories` | 打开抽屉时拉取，只读展示 |
| 读取/更新设置 | `GET / PATCH /api/v1/settings` | 按需传变更字段；清除某字段显式传 `null`；保存不阻塞其他未配置服务 |
| 单项服务检查 | `POST /api/v1/settings/services/{service}/checks` | 按钮进入 loading 态防连点；错误态直接展示 `error.message` |

## 5. 头像上传与回显

聊天页和设置页通过 `GET /api/v1/settings/persona/avatar` 显示同一张头像，默认播放随应用提供的 GIF。点击设置页头像后，选择一张 JPEG、PNG、GIF 或 WebP 图片（最大 5 MiB），用 `PUT /api/v1/settings/persona/avatar` 立即上传。请求体为 `multipart/form-data`，文件字段为 `file`。动图在页面上保留动画。自拍照片使用首帧作为人物参考，视频使用文字描述生成。

收到 `204` 后重新读取头像并同步更新两处显示。取消选择或上传失败时保留原头像。角色名字、人物设定和对话示例由底部保存按钮单独提交。

## 6. 推荐前端目录结构

```text
frontend/
├── index.html
├── package.json
├── vite.config.ts           # 开发时 proxy /api -> http://127.0.0.1:8000
└── src/
    ├── main.tsx
    ├── App.tsx              # 路由：/ 与 /settings，全局初始化与 Toast
    ├── styles/tokens.css    # 方案 A · 静谧月光 CSS 变量
    ├── api/
    │   ├── client.ts        # fetch 封装、统一 Error 解析、Idempotency-Key
    │   └── types.ts         # 与 openapi.yaml 1:1 对应的 TS 类型
    ├── hooks/
    │   ├── useMessages.ts   # 双游标分页（older_cursor / newer_cursor）与去重轮询
    │   └── useRecorder.ts   # MediaRecorder 封装与 20 MiB 校验
    ├── pages/
    │   ├── ChatPage.tsx     # 聊天主页面
    │   └── SettingsPage.tsx # 三板块设置页
    └── components/
        ├── MessageBubble.tsx    # text / audio / image / video / error parts 渲染
        ├── MemoryDrawer.tsx     # 「她记得的事」只读抽屉
        ├── ServiceCard.tsx      # 单个 AI 服务配置与测试卡片
        └── Lightbox.tsx         # 图片放大预览
```

## 7. 联调验收清单

- [ ] 首次打开自动完成 `conversations` → `visits` → `messages` 加载，刷新不重复产生问候。
- [ ] 仅配置「对话模型」即可正常文字聊天；未配置语音/图像/视频时，对应 `error` part 清晰展示并可跳转设置，不阻塞聊天。
- [ ] 三种 `reply_mode`（`text` / `audio` / `both`）切换即时生效，且任意模式下用户均可打字或发录音。
- [ ] 用户语音消息默认展示语音条，点击「查看转写」可展开文字。
- [ ] 「她记得的事」抽屉实时反映最新记忆，冲突更新后只展示最新事实。
- [ ] 设置页 5 项服务均支持独立保存、Key 脱敏显示/替换/清除与单项测试；TTS 测试可直接播放试听音频。
- [ ] 角色设定页点击头像可直接上传本地图片并同步更新聊天页头像，无任何外部图片 URL 输入框或多余备注文案。

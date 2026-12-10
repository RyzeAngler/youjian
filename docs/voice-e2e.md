# 又见本机语音链路复现

打开语音回复，发一条录音请角色用语音回答。看到自己的录音和转写，再听到角色的语音，就走完了一次录音识别、对话和语音合成。

## 启动与配置

在仓库根目录运行 `./start.sh`，打开终端显示的地址，默认是 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。已有实例时可以直接使用。想把测试对话放在单独的数据目录，可在空闲端口启动一个实例。

```sh
YOUJIAN_DATA_DIR="$(mktemp -d)" YOUJIAN_PORT=8766 ./start.sh
```

在「设置 → AI 服务」中检查三项服务。API Key 优先使用本机服务已有的配置。首次配置时，从对应供应商的控制台取得密钥，填入相应服务的 API Key 输入框并保存。默认数据目录的服务设置保存在 `backend/data/youjian.sqlite3`，设置页和设置 API 展示密钥状态。

| 设置项 | API 根地址 | 模型标识 | 密钥来源 |
| --- | --- | --- | --- |
| 对话模型 `llm` | `https://ark.cn-beijing.volces.com/api/v3` | `doubao-seed-2-0-mini-260428` | 方舟 API Key，或后端已有的 `YOUJIAN_ARK_API_KEY` |
| 语音识别 `stt` | `https://openspeech.bytedance.com` | `volc.seedasr.sauc.duration`（豆包语音识别 2.0 小时版） | 豆包语音控制台的 API Key |
| 语音合成 `tts` | `https://ark.cn-beijing.volces.com/api/v3` | `doubao-seed-audio-1-5-261128` | 方舟 API Key，或后端已有的 `YOUJIAN_ARK_API_KEY` |

在相应控制台确认这三个模型或资源已开通。第一次验证时，可在「聊天偏好 → 角色音色」选择「自动（模型默认）」。要复现指定音色的验证，选「Vivi 2.0」并点「试听」。本机实测从试听接口取回 44.1 kHz、约 1.79 秒的 WAV。[方舟音频生成 API](https://console.volcengine.com/ark/region:cn-beijing/docs/generate-audio-api) · [豆包语音一句话识别](https://docs.volcengine.com/docs/doubao-voice/unidirectional-streaming-automatic-speech-recognition-websocket?lang=zh)

从开通识别资源的项目获取语音 API Key。用默认项目时可直接打开管理页。[豆包语音 default 项目 API Key 管理](https://console.volcengine.com/speech/new/setting/apikeys?projectName=default)

## 在浏览器验证

1. 在「设置 → 聊天偏好」开启「语音回复」，返回聊天。
2. 点麦克风并允许浏览器录音，说「我在测试语音，请用语音回我一句你好」，再点一次结束并发送。
3. 在刚发出的录音气泡点「查看转写」，确认转写表达了语音回复的请求。角色选择语音时，合成成功后会出现一条播放气泡。点播放并听完这条回复。

开启「语音回复」后，模型会根据对话决定是否发语音。可以用上面这句明确的请求验证。

## 用本机 API 查看刚才的对话

把地址改成当前实例的实际端口。命令会查找最近一条用户录音，并列出关联到这条录音的角色消息。供应商鉴权由后端完成。

```sh
youjian_origin='http://127.0.0.1:8765'
youjian_api="$youjian_origin/api/v1"
youjian_conversation_id="$(
  curl -fsS "$youjian_api/conversations" |
    node -p 'JSON.parse(require("node:fs").readFileSync(0, "utf8")).items[0].id'
)"
youjian_messages="$youjian_api/conversations/$youjian_conversation_id/messages"
curl -fsS "$youjian_messages?limit=30" |
  node -e '
    const { items } = JSON.parse(require("node:fs").readFileSync(0, "utf8"))
    const recording = items.findLast(message =>
      message.role === "user" && message.parts.some(part => part.type === "audio"))
    if (!recording) {
      console.error("最近的聊天记录里没有用户录音。")
      process.exit(1)
    }
    const replies = items.filter(message => message.reply_to_message_id === recording.id)
    console.log(JSON.stringify({ recording, replies }, null, 2))
  '
```

核对 `recording.parts` 中的 `audio` 和转写 `text`，再看 `replies` 是否含角色的 `audio`，并确认没有重复展示朗读内容。把角色音频的 `media.url` 接到本机地址后，可在浏览器直接播放。

本机已有下方实测的 WebM 文件时，可在仓库根目录用同一段录音重新发送。先在「聊天偏好」开启「语音回复」，再执行以下命令并查询刚新增的这轮消息。

```sh
youjian_recording_key="$(node -p 'require("node:crypto").randomUUID()')"
curl -sSi -H "Idempotency-Key: $youjian_recording_key" \
  -F 'audio=@backend/data/verification/voice-e2e-input.webm;type=audio/webm' \
  "$youjian_messages"
```

发送成功返回 HTTP `201`，响应的 `parts` 包含用户录音和转写。稍等角色生成语音后，重跑上方的查询命令即可定位对应回复。

## 遇到失败时看哪里

可以在「设置 → AI 服务」单独点出错服务的「测试」。合成测试成功后点「试听」，先确认合成服务可以发出声音。

| 看到的现象 | 检查位置 |
| --- | --- |
| `503 service_not_configured` | 检查报错的服务卡片是否有 API 根地址、模型标识和密钥 |
| `502 provider_authentication_failed` 或 `provider_permission_denied` | 在对应控制台核对密钥归属、模型权限和资源是否已开通 |
| 录音发送返回 `415` 或 `422` | 用仓库内置 WAV 重试，确认表单文件字段为 `audio` |
| 角色只有文字 | 检查「语音回复」和合成试听。回复里的 `error.service: "tts"` 指向合成失败，`error.message` 给出原因 |

字段和状态码见 [OpenAPI 契约](openapi.yaml)，聊天消息的轮询与关联方式见 [联调流程](chat-flows.md)。

## 历史实测记录（文字附语音版本）

2026 年 12 月 10 日在独立测试数据目录完成一轮真实验证，服务配置见上表。语音识别使用已开通资源的豆包语音项目。

预制中文音频通过虚拟麦克风输入，浏览器用 MediaRecorder 录制并上传，识别、对话和合成均调用真实服务，回复通过聊天播放器播放。以下时间为北京时间。

| 事件 | 时间 | 结果 |
| --- | --- | --- |
| 浏览器发出录音 | 13:11:27.504 | WebM/Opus |
| 服务端接受消息 | 13:11:28.986 | HTTP `201`，转写为「我在测试语音，请用语音回我一句你好。」 |
| 收到角色文字 | 13:11:33.670 | 「好的，语音已经安排在发送队列里啦，稍等就能听到。」 |
| 收到角色音频 | 13:11:44.724 | 与文字关联到同一条录音，WAV，44,100 Hz，4.244 秒 |

浏览器里的角色音频完整播放了 4.244 秒。对返回的 WAV 再做一次语音识别，也得到排队提示。这一轮走通了录音转写、文字回复、语音送达和播放，角色回复的内容偏离了「回一句你好」的请求。

本机留存了原始 WebM 和角色回复 WAV，位于 `backend/data/verification/`，不随源码分发。评审可按上方录音步骤重新验证。

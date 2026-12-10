# 又见本机图像与视频生成验证

2026 年 12 月 10 日，在本机 `8765` 实例的「设置 → AI 服务」保存了以下配置。API 根地址为 `https://ark.cn-beijing.volces.com/api/v3`，两项服务使用本机后端已有的方舟凭据。选用 Flash 和 Mini 以控制验证成本。[方舟图像生成教程](https://docs.volcengine.com/docs/ark/image-generation-tutorial?lang=zh) · [方舟视频生成教程](https://console.volcengine.com/ark/region:cn-beijing/docs/video-generation-tutorial) · [方舟计费说明](https://docs.volcengine.com/docs/ark/model-pricing?lang=zh)

| 设置项 | 模型 ID | 本机样例 | 文件实测 |
| --- | --- | --- | --- |
| 图像生成 | `doubao-seedream-5-0-flash-260915` | `media-e2e-image.jpg` | 2496 × 1664，223,019 字节 |
| 视频生成 | `doubao-seedance-2-0-mini-260615` | `media-e2e-video.mp4` | H.264，496 × 864，24 fps，97 帧，4.041667 秒，629,472 字节 |

样本是 `backend/data/verification/` 下的本机留样，不随源码分发。评审可在聊天页按下方操作重新生成。

## 面试时在聊天页复现

1. 在仓库根目录运行 `./start.sh`，打开终端显示的地址。到「设置 → AI 服务」配置对话模型和要演示的生成服务。方舟对话可用已开通的 `doubao-seed-2-0-mini-260428`，图像和视频可参照上表。使用相应账号已配置的 API Key，或在各服务的 API Key 输入框中保存自己的方舟密钥。
2. 演示视频时，在「设置 → 聊天偏好」打开「视频发送」。回到聊天，发送下表对应的一句。

   | 媒体 | 可以直接发送的消息 |
   | --- | --- |
   | 图片 | 给我发一张照片吧，拍你窗边木桌上的白色马克杯。 |
   | 视频 | 给我发一段短视频吧，拍窗边的白色马克杯和轻轻晃动的窗帘，不用出镜。 |

3. 等本轮新媒体出现。点图片打开大图，点视频播放并确认进度在前进。需要下载时，可在浏览器里对新图片或视频选择另存为，也可以从开发者工具的「网络」面板复制对应的 `/api/v1/media/...` 请求地址，在新标签页打开后保存。

## 后端适配器实测

上述本机样例由又见的图像和视频适配器各直接提交一次生成，下载后在本地解码。视频请求使用 4 秒、480p、9:16、静音，轮询同一个任务到成功，完整解码了 97 帧。验证完成时「语音回复」开启，「视频发送」关闭。

- 图像提示词「自然晨光下的白色陶瓷马克杯，置于窗边浅色木桌上。一张写实、干净的日常照片。」
- 视频提示词「固定镜头拍窗边木桌上的白色陶瓷杯，薄窗帘轻轻晃动，晨光在木桌上缓慢移动。自然日常手机视频，无人物。」

这两个样例验证了供应商生成、下载和本地解码。交付版视频使用文生视频，自拍视频也只提交文字描述。照片另有本地请求测试，检查自拍照片使用角色头像首帧。

## 复核本机留存文件

已留存上表样本时，从仓库根目录执行以下命令查看媒体属性并解码视频。新生成的文件也可以替换相应路径。

```sh
ffprobe -v error -show_entries stream=codec_name,width,height -of json \
  backend/data/verification/media-e2e-image.jpg
ffprobe -v error -count_frames \
  -show_entries stream=codec_name,width,height,avg_frame_rate,nb_read_frames:format=duration \
  -of json backend/data/verification/media-e2e-video.mp4
ffmpeg -v error -xerror -err_detect explode -i backend/data/verification/media-e2e-video.mp4 \
  -map 0:v:0 -f null -
```

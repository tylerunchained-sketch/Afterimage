# 接入已有模型

Afterimage 不替用户选择硬件、模型、量化或显存参数。用户自己的 Agent 可以准备已有服务、权重、运行环境和启动参数。桌面 **模型设置** 和命令行使用同一份 JSON。用 `doctor` 查看当前目录。配置不随项目或 Skill 分发。

## 接入方式

每个角色填一个 `model` 名称和一种接入方式。`visual` 看图，`audio` 听原声，`asr` 可选，只用于明确启用的听写。省略 `asr` 时由声音模型承担听写，仍需单独选择。若服务不能听写，接入支持原语言转写的独立模型。

### 已经启动的服务

```json
{
  "visual": {
    "model": "existing-vision",
    "base_url": "http://127.0.0.1:8100/v1"
  },
  "audio": {
    "model": "existing-audio",
    "base_url": "http://127.0.0.1:8101/v1",
    "structured": true
  },
  "auto_review": true
}
```

将示例名称、地址改成已有服务的实际值。API 根地址后会加 `/chat/completions`。仅向已配置的接口提交对应片段，不发停止、卸载或重配命令。服务端自身是否记录请求由该服务决定。对本机之外的地址，先明确告知用户会发送所选图片或原声，取得同意后再在对应角色里设置 `"allow_remote": true`。需要鉴权时，`key_env` 只写已有的环境变量名，不把密钥填入 URL 或文件。

### 由 Afterimage 启动和释放

```json
{
  "visual": {
    "model": "local-vision",
    "command": [
      "D:/Runtime/llama-server.exe",
      "-m", "D:/Weights/vision.gguf",
      "--mmproj", "D:/Weights/vision-projector.gguf",
      "--host", "127.0.0.1", "--port", "{port}"
    ],
    "startup": 240,
    "timeout": 120
  }
}
```

这是一个角色的模板，声音角色按实际服务能力另外配置，也可以一边自管、一边使用外部服务。找不到文件时不得自行下载替代权重。参数列表的第一项是可信的服务程序，后续每个参数独占一项，路径可以有空格。使用绝对路径。不要填 shell 命令行或转发器，不要把同一个已有进程当成新建进程。自管服务应始终绑定本机，使用提供的动态 `{port}`。可设置工作目录 `cwd`、就绪检查路径 `health`（默认 `/health`）和 API 路径 `api_path`（默认 `/v1`）。

后台只保留一个自管模型。换服务时释放上一个，结束后释放最后一个。Windows 用独立作业对象托管实际启动的子进程，意外关闭时一起退出。模型文件和其他软件的进程不受影响。

## 请求与输出

- 画面请求的用户内容由按播放时间排列的 JPEG `image_url` 数据和说明组成。声音与听写各用一个 WAV `input_audio` 和独立说明。这里的服务需要支持这些输入类型，普通文本聊天服务不够。
- 两个分镜预设在每张图前附图号与片段内秒数，分别用动画或真人的说明收尾。常规预设仍把时间列表排在图片之后。若服务只支持所有图片在前，可先选择对应的常规预设。分镜预设不额外发送片段外的图片。
- 新的画面任务和原片取图按视频流标注的[像素宽高比](https://ffmpeg.org/ffmpeg-filters.html#setdar_002c-setsar)生成方形像素的 JPEG。对明确标记为 BT.2020 且采用 PQ 或 HLG 的画面，通过 [FFmpeg 色彩转换](https://ffmpeg.org/ffmpeg-filters.html#scale)生成 sRGB 预览。不会仅凭 10 位色深判定 HDR。预览适合辨认画面，不能用来核定母版亮度、精确调色或动态 HDR 效果。旧任务恢复时沿用当时的取样规则，已保存的图不改写。
- 声音模型可能原样复述或翻译台词，这些字句仍属于未核实听感。`structured` 为可选开关，启用时声音和听写请求使用单字段 JSON Schema。服务需支持 `response_format`，返回的原始字符串和字段文本都能回查。
- `timeout` 为单次请求的网络超时秒数，`startup` 是自管就绪等待秒数。`max_tokens` 可按角色调整。需要时可把支持的采样与聊天模板选项放入 `options`。给高清复核留足上下文，并检查 `finish` 及疑点标签。不要用降低取样精度掩盖接口容量问题。
- 顶层 `auto_review` 默认为真。遇到截断、辨认疑点、无声判断与样本冲突等情况，系统可另外安排一次复核。手动指定时间复核始终可用。

## 本机验证

```powershell
.\Afterimage.cmd models .\models.local.json
.\Afterimage.cmd models .\models.local.json --apply
.\Afterimage.cmd doctor
.\Afterimage.cmd probe "D:/Films/test.mkv" --kind visual --from 30 --to 36 --measure-gpu
.\Afterimage.cmd probe "D:/Films/test.mkv" --kind audio --track 1 --from 30 --to 36
```

先在当前电脑约定可用资源和时段。可指定独立的 `--home` 测试配置。校验不会启动服务，试跑会。桌面试跑使用已保存的设置。试跑结果只返回给操作者，不写入正式观察。若测试听写，先确认用户确实选择了这项功能。

用有明确动作、清晰文字和可辨声音的短片逐项检查，不能以 HTTP 成功代替内容验收。再换一段画面与声音不相关的素材，检查描述有没有串路。全零音频会绕过推理，不能用作模型听音能力的唯一验证。

`loaded_seconds` 为自管启动开销，`total_seconds` 含取样、请求和资源释放。`worker_peak_mib` 与 `model_peak_mib` 是各进程的生命周期工作集峰值，不能相加视为同一时刻的占用。外部进程不做归属推断。显式传入 `--measure-gpu` 才通过 nvidia-smi 在检查点采样整机显存，包括其他程序。采样可能错过瞬时峰值，取不到时返回空值。

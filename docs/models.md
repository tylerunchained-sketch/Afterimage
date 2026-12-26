# 选择本机模型或云端 API

没有独立显卡也可以使用 Afterimage。桌面负责在本机解码和整理资料，画面、原声与听写可分别选择服务。讨论影片的 Agent 使用它自己的模型和授权。登录 Codex 等工具不会自动给 Afterimage 提供 API Key。

## 第一次接入

1. 打开 **模型设置**，在需要的项目旁点 **配置…**。选择服务来源，确认模型 ID 和地区。下表是可用的接入方式，初始模型名可按账号实际权限修改。
2. 选择 **填写 API Key** 或 **环境变量名**。前者使用 Windows DPAPI 按当前账户和 API 根地址加密，配置里只有 `key_dpapi` 密文。换电脑、账户或地址后请重新填写。后者只需变量名，如 `OPENAI_API_KEY`。环境变量修改后需重启面板和旧后台。请勿把原始密钥发给 Agent 或放进 JSON。
3. 点 **放入草稿**，核对三行配置。不想做的项目点 **暂缓**，然后点 **保存**。使用外部服务时核对目的地址。保存不会发出试跑请求，运行中的队列会从下一项任务读取新设置。
4. 点 **小样本试跑**，分别选择画面、声音或听写，核对真实效果。试跑也会调用相应服务。保存后试跑和队列仅使用已保存配置。设置检查通过只代表格式和本机条件满足。

| 来源 | 画面理解 | 声音理解 | 台词听写 |
| --- | --- | --- | --- |
| [OpenAI](https://developers.openai.com/api/docs/guides/images-vision/) | Responses 多图 | [音频聊天](https://developers.openai.com/api/docs/guides/audio-chat-completions/) | [专用转写](https://developers.openai.com/api/docs/guides/speech-to-text/) |
| DeepSeek | [deepseek-flash](https://api-docs.deepseek.com/guides/vision/) | 暂无预设 | [ASR](https://api-docs.deepseek.com/guides/asr/) |
| [Google Gemini](https://ai.google.dev/gemini-api/docs/openai) | 多图 | 音频输入 | 音频输入 |
| [阿里云百炼 · 千问](https://www.alibabacloud.com/help/en/model-studio/vision) | 视频帧序列 | 暂无预设 | 暂无预设 |
| [Groq](https://console.groq.com/docs/speech-to-text) | 暂无预设 | 暂无预设 | Whisper |
| 自定义 API / 本机服务 | 按模型能力选择 | 按模型能力选择 | 聊天理解或专用转写 |

**只有 DeepSeek** 可以配置画面，暂缓声音理解。需要时给台词听写单独配置 DeepSeek ASR，导入时明确选择听写。已有文字字幕直接读取。语音转写无法替代对音乐、环境音或语气的描述。也可在同一份资料库混用本机和不同云端服务。

**以后补做** 在模型设置中恢复或配置暂缓项目，保存后再开始队列。暂缓不删除设置和进度，未做的部分不会显示为完成。相同配置可复用断点。更换模型后，已完成的层保留，未完成的层可能建立新版本。失败项仍需重试。没有单独配置听写时，暂缓声音会连同沿用它的听写一起暂缓。已排队但尚未决定字幕处理方式的影片仍需先作选择。

**会发出什么** 画面只发取样 JPEG 和提示，原声与听写各发选定音轨的短 WAV。连续处理整集时，音频片段可能覆盖整集。程序不会把原视频打包交给模型。API 调用由服务商按用户账户计费。已有资料的本机检索无需再次分析。

## 自定义兼容接口

填写 API 根地址，包含服务要求的版本前缀。地址中不要夹带空格、密钥或查询参数。百炼用户可在千问预设里直接粘贴工作空间地址，保存前核对地区和域名。程序按 `api` 追加下表路径，使用 Bearer 鉴权。旧配置继续默认用 `chat`。支持自定义部署和兼容网关，不适用于只接受整片上传、异步轮询或不同签名方式的服务。

| api | 请求路径 | 使用说明 |
| --- | --- | --- |
| `chat` | `/chat/completions` | 画面使用 image_url，声音使用 input_audio，请选支持相应输入的模型 |
| `responses` | `/responses` | 多图或 [WAV 音频](https://developers.openai.com/api/docs/guides/audio-understanding/)，提取助手返回的文本 |
| `frames` | `/chat/completions` | 千问 video 帧列表。少于 4 帧改用同一模型的多图格式。可改用[工作空间所在地区的地址](https://www.alibabacloud.com/help/en/model-studio/regions) |
| `transcriptions` | `/audio/transcriptions` | multipart 表单提交 WAV 和模型 ID，返回 JSON 的 text |
| `deepseek_asr` | `/tools/asr` | 根地址含 /v1，仅提交 WAV，配置中 model 填 asr |

顶层 `"defer": ["audio"]` 暂缓声音理解，项目名可用 `visual`、`audio`、`asr`。恢复时移除对应项。专用转写接口使用服务自身的转写规则，不发送聊天提示或采样参数。服务返回空文本、空白字符或只有点号和省略号时，程序会标记“未转写出文字”，不能据此断定原声无人说话。

Afterimage 不替用户选择硬件、模型、量化或显存参数。用户自己的 Agent 可以准备已有服务、权重、运行环境和启动参数。桌面 **模型设置** 和命令行使用同一份 JSON。用 `doctor` 查看当前目录。配置不随项目或 Skill 分发。

## 接入方式

每个角色填一个 `model` 名称和一种接入方式。`visual` 看图，`audio` 听原声，`asr` 可选，只用于明确启用的听写。省略 `asr` 时由声音模型承担听写，仍需单独选择。若服务不能听写，接入支持原语言转写的独立模型。

### 已经启动的聊天服务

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

把服务程序、配套动态库、权重分片和投影文件放在长期保留的目录，避免系统临时目录或会被升级覆盖的解压目录。Afterimage 会沿用当前资料库保存的路径。换了安装位置或版本后，请检查 **模型设置** 里的路径。遇到安全软件告警时先停下，核实文件来源和安全报告，不要为恢复队列直接添加排除项。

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

如果自管服务使用 `.basalt` 权重，在 **高级设置** 的 `command` 数组里把文件路径写成单独一项。检查设置时会像检查 `.gguf` 一样确认文件存在。文件大小或修改时间变化会影响断点匹配。请按所用服务填写启动参数，桌面的 llama-server 向导仍用于 GGUF。权重和服务程序需要自行准备。

## 并发处理片段

默认每次只发一个请求。服务支持同时处理多个片段时，打开 **模型设置 → 高级设置**，在已有的 `visual`、`audio` 或 `asr` 对象里加入 `"concurrency": 2`，与 `model` 同级。保留已有地址、密钥配置和其他角色。下面的例子只给画面开启两个并发请求。

```json
{
  "visual": {
    "model": "existing-vision",
    "base_url": "http://127.0.0.1:8100/v1",
    "concurrency": 2
  },
  "audio": {
    "model": "existing-audio",
    "base_url": "http://127.0.0.1:8101/v1"
  }
}
```

1. 点 **检查设置** 和 **保存**。填正整数，填 `1` 或删掉这个字段就恢复串行。听写沿用声音模型时也沿用它的并发数。用 `doctor` 可查看各项当前配置。
2. 用 **小样本试跑** 选一段能分成多个片段的素材，例如 30 秒，比较总耗时、输出和显存。并发只作用于当前任务里的片段，队列仍按原顺序切换任务。它不会更改服务端的并行参数、模型或取样密度。
3. 结果即使乱序返回，也会按原片时间依次写入。某段最终失败时，只保留它之前连续保存的部分。修复后重试会从断点继续。只调整并发数可以复用本版保存的进度。

并发可能增加内存和显存占用，或触发服务限流。暂停、插队或失败时，已发出但尚未保存的片段可能仍在服务端处理，恢复后可能再次请求和计费。先核对服务容量与费用，再处理整季。

## 换模型时保留观察方式

画面、声音和听写分别接入。换画面模型时只需修改 `visual`，检查新服务支持的输入、`options` 和输出预算。提示词按任务选择，模型名称不参与选择。旧模型的思考预算、聊天模板和启动参数可能不适用于新服务。沿用声音模型听写时，仍须明确选择听写。

以下字段写在对应角色的 `model` 旁边。已有设置可以原样使用。

| 场景 | 高级设置 | 效果 |
| --- | --- | --- |
| 分镜服务要求图片连续排列 | 在 `visual` 加 `"image_layout": "images_first"` | 图片在前，图号、相对时间和分镜要求合在后面。所有取样图及其顺序保留。省略或用 `"auto"` 沿用原排列。 |
| 用同一份听音要求比较纯文本与 JSON | 在 `audio` 加 `"prompt_style": "standard"` | 两种返回格式共用完整的听音提示。省略时，旧的结构化首遍请求沿用两三句的写法，保持已有断点。 |
| 换模型后频繁截断，想单独试较短的写法 | 在 `visual` 或 `audio` 加 `"prompt_style": "concise"` | 提示模型少重复，保留关键变化和疑点。不会减帧、缩短音频、降低输出上限或压缩逐字听写。 |

先用同一段素材做[小样本试跑](#本机验证)，再看动作、短暂表情、小字和微弱声音的覆盖。只改一个变量，便于区分模型、提示和接口的影响。更换模型或调整这些字段可能让未完成任务另起版本。已保存记录保留，不会追溯补跑。

## 聊天接口的请求与输出

- 画面请求的用户内容由按播放时间排列的 JPEG `image_url` 数据和说明组成。声音与听写各用一个 WAV `input_audio` 和独立说明。这里的服务需要支持这些输入类型，普通文本聊天服务不够。
- 两个分镜预设默认在每张图前附图号与片段内秒数，分别用动画或真人的说明收尾。常规预设把时间列表排在图片之后。分镜预设不额外发送片段外的图片。
- 新的画面任务和原片取图按视频流标注的[像素宽高比](https://ffmpeg.org/ffmpeg-filters.html#setdar_002c-setsar)生成方形像素的 JPEG。对明确标记为 BT.2020 且采用 PQ 或 HLG 的画面，通过 [FFmpeg 色彩转换](https://ffmpeg.org/ffmpeg-filters.html#scale)生成 sRGB 预览。不会仅凭 10 位色深判定 HDR。预览适合辨认画面，不能用来核定母版亮度、精确调色或动态 HDR 效果。旧任务恢复时沿用当时的取样规则，已保存的图不改写。
- 声音模型可能原样复述或翻译台词，这些字句仍属于未核实听感。`structured` 为可选开关，启用时声音和听写请求使用单字段 JSON Schema。服务需支持 `response_format`，返回的原始字符串和字段文本都能回查。
- `timeout` 为单次请求的网络超时秒数，`startup` 是自管就绪等待秒数。`max_tokens` 可按角色调整。需要时可把支持的采样与聊天模板选项放入 `options`。给高清复核留足上下文，并检查 `finish` 及疑点标签。不要用降低取样精度掩盖接口容量问题。
- Chat 接口可返回字符串或由 `text`、`output_text` 组成的文本块列表。独立的推理块不会进入观察。常见的长度截止标记会保留为“输出未完”，包括被截断的结构化听音回答。
- 顶层 `auto_review` 默认为真。遇到截断、辨认疑点、无声判断与样本冲突等情况，系统可另外安排一次复核。新结果也识别“待确认”“需要复核”“需核对”等独立标题，以及画面描述中的“无法辨识”“模糊不清”。这可能增加复核用时和云端费用。关闭自动复核仍保留疑点和原文，手动指定时间复核始终可用。

## 本机验证

在高级设置中只写环境变量名，下面是只用 DeepSeek 看画面、暂缓声音的配置示例。文本字幕仍读取。若还需要听写，单独在 **台词听写** 配置相应服务。

```json
{
  "visual": {
    "model": "deepseek-flash",
    "base_url": "https://api.deepseek.com",
    "api": "chat",
    "allow_remote": true,
    "key_env": "DEEPSEEK_API_KEY",
    "options": {"thinking": {"type": "disabled"}}
  },
  "defer": ["audio"]
}
```

下面是独立的命令示例。试跑声音前先配置并启用声音理解。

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

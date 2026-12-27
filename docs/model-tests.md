# 选本地模型与读懂实测结果

[回到首页](../README.md) · [本地和云端的接入步骤](models.md#第一次接入) · [提示词编写指南](../skills/afterimage/references/prompts.md)

**先选能处理你要发的内容的模型。** 画面理解需要一次看多张图片。声音理解需要听出环境声、人声、音乐和停顿。只会把语音转成文字的 ASR 模型适合台词听写。三项可以分开配置，听写也可以沿用能听写的声音模型。

## 下载哪些文件

以下是 2026 年 12 月 27 日核对的单卡起点，假设画面和声音**分时加载**。只有 RTX 5090 32 GB 这套组合在本项目做过实机测试。24 GB 和 16 GB 的建议依据上游提供的文件、输入能力和运行条件，尚未在相应显卡上验收。

| 显卡与用途 | 主文件 | 配套文件 | 下载量约 |
| --- | --- | --- | ---: |
| 32 GB · 画面，测试用 RTX 5090 | [Muse-Glimmer-1.5-30B-NVFP4.basalt](https://huggingface.co/jesdga/Muse-Glimmer-1.5-Basalt) | 已包含视觉部分 | 17.98 GiB |
| 24 GB · 画面，也适合不走 Basalt 的 32 GB 机器 | [Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/main) | `mmproj-Muse-Glimmer-1.5-30B-INT4.gguf` | 16.16 GiB |
| 16 GB · 画面 | [Qwen3.5-9B-Q8_0.gguf](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/tree/main) | `mmproj-F16.gguf` | 9.73 GiB |
| 32 GB 或 24 GB · 声音 | [Qwen3-Omni-30B-A3B-Instruct-Q4_K_M.gguf](https://huggingface.co/ggml-org/Qwen3-Omni-30B-A3B-Instruct-GGUF/tree/main) | `mmproj-Qwen3-Omni-30B-A3B-Instruct-Q8_0.gguf` | 18.52 GiB |
| 16 GB · 声音，也可给 24 GB 留出余量 | [Qwen2.5-Omni-7B-Q8_0.gguf](https://huggingface.co/ggml-org/Qwen2.5-Omni-7B-GGUF/tree/main) | `mmproj-Qwen2.5-Omni-7B-Q8_0.gguf` | 8.98 GiB |
| 可选 · 单独听写 | [Qwen3-ASR-1.7B-Q8_0.gguf](https://huggingface.co/ggml-org/Qwen3-ASR-1.7B-GGUF/tree/main) | `mmproj-Qwen3-ASR-1.7B-Q8_0.gguf` | 2.35 GiB |

下载量按表中所选文件的字节总数除以 2³⁰ 计算，不含推理程序。**运行时还要为上下文、取样图、并发请求和桌面留出显存。** 每行只取对应的文件。GGUF 的 `mmproj` 负责把图像或声音交给模型，要从同一模型的文件页配套下载。Glimmer 1.5 不能混用初代投影，先不下载可选的 `dflash` 草稿模型。[llama.cpp 多模态说明](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md) · [Meta 部署说明](https://dev.meta.ai/docs/muse-glimmer/deploy)

### 怎么按设备取舍

- **32 GB**。开发机的 [Basalt 0.11.0](https://github.com/jesdga95/basalt/blob/v0.11.0/README.md) 路线需要 NVIDIA Blackwell 主卡。显存相同但架构不同，可选上表的 GGUF 组合。[Meta 的量化说明](https://dev.meta.ai/docs/muse-glimmer/quantization)也区分了 NVFP4 和 GGUF 的适用环境。
- **24 GB**。想用同系列的 Glimmer，优先试官方 INT4 GGUF。确认所用 llama.cpp 构建支持 **Glimmer 1.5 图像输入**，用多图试跑验证。只会正常聊天还不够。声音另起一次试跑，30B 方案在开发机上的全卡峰值已经接近 22 GiB。若桌面或其他服务占用较多，优先换 7B 声音模型。
- **16 GB**。先试 9B 画面和 7B 声音。仍吃紧时，画面可换同页的 `Qwen3.5-9B-Q6_K.gguf`，搭配同一 F16 投影约 7.80 GiB。也可仅将画面交给云端，或在本机暂缓声音。
- **想单独听写**。有合适的文本字幕就直接读取。没有字幕时可以先试 Omni 听写。如果主要想转写台词，另选 [Qwen3-ASR](https://huggingface.co/ggml-org/Qwen3-ASR-1.7B-GGUF) 时，使用支持该模型及 `/v1/audio/transcriptions` 的服务，在 **台词听写** 选 **自定义 API / 本地服务 → Audio Transcriptions**，根地址填到 `/v1`。请先核对[服务支持的接口](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)，再用有对白的片段试跑。

如果用的是 16 GB Blackwell 显卡，又想试 Glimmer，可另看 [Basalt 0.11.0 的显存分档](https://github.com/jesdga95/basalt/blob/v0.11.0/docs/models/museglimmer.md)和 [STQ 3.00 bpw 版本](https://huggingface.co/florian862-art/Muse-Glimmer-1.5-30B-STQ-Basalt/tree/main)。这是另一种量化，项目没有验证它的画面质量。已有 [Windows 16 GB 显存紧张的报告](https://github.com/jesdga95/basalt/issues/4509)，建议先从 9B 方案开始。

## 下载后怎么启动

### 使用 GGUF

1. 下载适合本机的 [llama.cpp Windows 发行包](https://github.com/ggml-org/llama.cpp/releases)，完整解压，保留 `llama-server.exe` 旁的运行库。把主文件和投影放到升级 Afterimage 时不会覆盖的目录。
2. 例如在 16 GB 机器上，打开 **模型设置 → 画面理解 → 配置… → 本机 llama-server 与已有权重**。**服务程序** 选 `llama-server.exe`，**模型权重** 选 `Qwen3.5-9B-Q8_0.gguf`，**多模态投影** 选同页的 `mmproj-F16.gguf`。核对自动填入的模型名称，点 **放入草稿**。
3. 在 **声音理解** 重复以上操作，换成表中 Omni 的主文件和投影。只试画面可先点 **暂缓**。点 **检查设置 → 保存**，再选 **小样本试跑**。这个方式由 Afterimage 启动服务，无需先开两个常驻进程。

### 使用 Basalt

先按 [Windows 安装步骤](https://github.com/jesdga95/basalt/blob/v0.11.0/README.md)准备对应的 [0.11.0 运行环境](https://github.com/jesdga95/basalt/releases/tag/v0.11.0)。在包含 `pyproject.toml` 的目录完成 `uv sync`。下载上表中的 NVFP4 文件，不要在 GGUF 向导里选 `.basalt` 文件。

如果已经有服务在运行，直接用[已有服务的接法](models.md#已经启动的聊天服务)。要让 Afterimage 代为启动和释放，可在 **模型设置 → 高级设置** 里只替换 `visual` 对象，保留原来的声音、听写等设置。下例把安装目录写成 `D:/AI/Basalt`，请按实际位置改好工作目录、程序、权重和 Python 路径。客户端和服务端先各用 1 路。

```json
{
  "visual": {
    "model": "Muse-Glimmer-1.5-30B-NVFP4",
    "cwd": "D:/AI/Basalt",
    "command": [
      "D:/AI/Basalt/bin/basalt.exe", "serve",
      "D:/AI/Weights/Muse-Glimmer-1.5-30B-NVFP4.basalt",
      "--python", "D:/AI/Basalt/.venv/Scripts/python.exe",
      "--alias", "Muse-Glimmer-1.5-30B-NVFP4",
      "--host", "127.0.0.1", "--port", "{port}",
      "--vision", "dynamic", "--kv", "int8",
      "--max-context", "16384", "--max-running", "1",
      "--spec", "0", "--health-loading", "503"
    ],
    "concurrency": 1,
    "timeout": 180,
    "max_tokens": 1024,
    "options": {"reasoning_effort": "low", "reasoning_budget_tokens": 160}
  }
}
```

保留动态端口占位符 `{port}`。保存后如需使用项目里的示例，在 **画面提示词 → 选择文件…** 指定副本并再次保存。服务程序和命令参数由你控制，换用其他推理引擎时请按它的文档调整。

## 这台开发机实际怎么跑

Windows 11、单张 NVIDIA GeForce RTX 5090 32 GB。以下是近期测试与当前配置的对应关系。Afterimage 默认逐段请求，开发机另行调过并发。直接复用外部服务时，其他已加载的权重仍然占显存。

| 项目 | 开发机用法 |
| --- | --- |
| 画面理解 | Muse Glimmer 1.5 30B NVFP4，Basalt 0.11.0，动态视觉输入、INT8 KV、上下文 16,384、关闭推测解码。服务和客户端均设 16 并发。单次输出上限 1,024 tokens，低推理档，推理预算 160 tokens |
| 画面提示词 | 按模型 ID 绑定[随附的 Glimmer 中文示例](../prompts/muse-glimmer-1.5-30b-zh.json)。绑定由用户选择，安装后不会自动替换内置提示 |
| 声音理解 | Qwen3-Omni-30B-A3B-Instruct，llama.cpp，主权重 `Q4_K_M`、投影 `Q8_0`、上下文 8,192、单请求、结构化听音，当前用内置声音提示 |
| 台词听写 | 没有另设模型。选择听写时沿用声音服务，使用独立的听写指令 |

### 全卡显存采样

| 测试 | 取样和负载 | 全卡采样峰值 |
| --- | --- | ---: |
| 12 月 25 日 · Glimmer 画面 | 48 个预先准备的动画分镜片段，16 路并发 | 21,656 MiB，约 21.1 GiB |
| 12 月 27 日 · Glimmer 画面 | 568 次请求的整轮测试，包括首遍、标准档补测、高清复核、合成卡和重复或倒序对照 | 27,342 MiB，约 26.7 GiB |
| 12 月 20 日 · Qwen3-Omni 声音 | 3 轮独立测试，加载前为 1,616 MiB | 22,200–22,204 MiB，约 21.7 GiB |

读数来自 `nvidia-smi`，包含桌面和其他程序，间隔采样也可能漏掉瞬时峰值。第二轮画面测试有其他图形负载，不能把两次画面测试的差额全算成高清复核开销。声音测试相对加载前增加约 20.1 GiB，未单独测量听写。此前首页的 25.1 GiB 是旧画面模型 Qwen4-35B-A3B 的历史读数。

### 并发能省多少时间

12 月 25 日，使用同一批 48 个动画分镜片段，固定画面取样、内置提示、生成预算和随机种子。Basalt 的 `--spec 0` 关闭推测解码。计时从提交已准备好的请求开始，不含载入模型、视频解码、后续复核、声音和写入资料库。

| 同时请求数 | 48 段总耗时 | 总耗时除以 48 | 正常结束 |
| ---: | ---: | ---: | ---: |
| 8 | 119.15 秒 | 2.48 秒/段 | 48/48 |
| 12 | 109.79 秒 | 2.29 秒/段 | 48/48 |
| 16 | 104.10 秒 | 2.17 秒/段 | 48/48 |

每段均摊时间反映批量吞吐量，单个请求可能等待更久。**不能据此推算一整集的实际处理时间。** 先以 1 路完成试跑，再用同一段含多个片段的素材试 2 路，比较总耗时、报错和显存。服务端也要支持并行。[在 Afterimage 中设置并发](models.md#并发处理片段)

## 给 Glimmer 换提示词，效果如何

12 月 27 日，在 0.8.17 开发版上用同一个 Glimmer 模型比较内置提示和 1.0.0 随附的画面示例。主组为未参与选词的 56 个片段，共 420 张取样图。每段分别测常规写法和分镜，另选 20 段测通用写法，因此每套提示有 132 个任务。两套提示中有 53 对实际请求完全相同。

| 同图对照 | 内置提示 | 随附的 Glimmer 提示 |
| --- | ---: | ---: |
| 首遍正常结束 | 130/132 | 131/132 |
| 触及输出长度上限 | 2 | 1 |
| 输出 tokens，含推理 | 80,308 | 74,791 |
| 产生的自动复核计划 | 14 | 12 |
| 真人分镜完整描述的预设观察点 | 36/42 | 28/42 |
| 动画分镜完整描述的预设观察点 | 35/42 | 35/42 |

**正常结束只表示回答写完了。** 另取同两部真人作品的 32 个新片段，对照事先列出的 96 个观察点。内置写法完整覆盖 82 个，随附写法覆盖 72 个。按 64 个问题找回来源时，目标出现在前五名的次数分别为 24 和 23。两个指标衡量的事情不同。观察点评分由参与选词的同一评估者在隐藏回答来源后完成，样本有限。

- **看真人构图、遮挡和动作过程**，建议先保留内置提示。若已挂载文件，在 **画面提示词** 点 **恢复内置 → 保存**。这会切回当前模型所有画面类型的内置提示。
- **想控制动画动作描述的篇幅**，可试随附文件。主组里 7 对动画动作请求都正常结束，输出从 5,652 降至 4,120 tokens。换写法仍要核对末图和瞬间动作。
- **自己比较**，在 **小样本试跑** 里固定片段、档位、画面类型和模型，只换提示文件。先在原片上挑几个明确的动作、字样或声响，再看两次回答各自写到了什么。试跑不写入正式资料库。

本页只列汇总。真实片源、取样图、模型原始回答和个人设置不随项目发布。1.0.0 的功能测试另用合成影片和模拟服务，详见[验证方法](verification.md)。

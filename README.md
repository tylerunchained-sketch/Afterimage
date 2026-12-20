# Afterimage

**和你的本地 Agent 聊电影、动画和剧集，随时回到原片核对。**

A local-first video analysis and retrieval tool for people and their AI agents. Windows x64 · 中文界面 · GPLv3

> 我看到第三集 12 分 30 秒。下雨那天，他一直站在人群外面吗？能找两个镜头对照一下吗？

Afterimage 把本机视频整理成带时间的画面、声音和字幕记录。你可以用自己的话找镜头，让 Agent 先读几条摘录，再打开分镜或回听原声。整季可以提前处理，讨论时只查这次明确看过的部分。

[Windows 下载与版本记录](https://github.com/tylerunchained-sketch/Afterimage/releases) · [为什么做这个项目](docs/story.md) · [使用手册](docs/guide.md) · [接入模型](docs/models.md) · [Agent Skill](skills/afterimage/SKILL.md)

![0.1.0 到 0.8.0，从原文时间线到按动作找镜头、逐帧核对和跨集角色候选。自动化测试从 31 项增至 249 项。](docs/progress.png)

**没有独立显卡也能用。** 可以只用云端 API 处理新片，也可以只在本机读文本字幕。使用自己的服务账户，资料库仍保存在本机。想在本机跑模型，可以先看[测试环境与显存占用](#测试环境与显存占用)。

## 第一次使用

1. **下载 Windows x64 版。** 在 Releases 的 Assets 中找以 `-windows-x64.zip` 结尾的文件，完整解压到本机文件夹，双击 **Afterimage.exe**。保留同目录下的 `_internal` 和 `skills`。GitHub 自动生成的 **Source code** 是源码包，运行方式见[开发环境](docs/guide.md#另建开发环境)。
2. **先试一小段。** Windows 包已含 Python 运行环境。导入新片需要另装 [FFmpeg 和 FFprobe](https://ffmpeg.org/download.html#build-windows)，让两条命令在 PATH 可用。在 **模型设置** 分别给画面、声音和听写选择本机模型或云端 API。可以混用 OpenAI、DeepSeek、Gemini、千问、Groq 和[自定义服务](docs/models.md)，暂时不用的项目可以稍后补做。保存后点 **小样本试跑**。云端服务会收到对应的取样图片或原声片段。
3. **拖入视频，核对音轨和字幕。** 选“标准”，加入队列，点 **开始处理**。缺字幕时可以标记缺失继续。处理完，在 **影视资料** 填写 **本次看到**。看完两集填 `2`，第三集只看到 12 分 30 秒填 `3@12:30`。
4. **自己查，或接着聊。** 点 **找镜头** 试试“站在人群外面”。点左侧 **接入 Agent**，把指引交给可信的本地 Agent。进入新对话请重新说明作品名和进度。关闭面板和模型后，已有图文仍可查。

## 测试环境与显存占用

我们用一台 Windows 11 电脑和**单张 NVIDIA GeForce RTX 5090（32 GB 显存）**，通过 llama.cpp 运行下面两个模型。画面和声音的采样、提示词与复核流程都基于这套环境调优，并用实际影片检查效果。整集测试时，画面分析完成后先卸载画面模型，再加载声音模型，**两者的显存占用不用相加**。

| 用途 | 本地模型 | GGUF 量化 | 上下文长度 | 显存增量 | 全卡显存峰值 |
| --- | --- | --- | ---: | ---: | ---: |
| 画面理解 | Qwen4-35B-A3B | `UD-Q4_K_M` | 12,288 tokens | 约 23.5 GiB | 约 25.1 GiB |
| 声音理解 | Qwen3-Omni-30B-A3B-Instruct | `Q4_K_M` | 8,192 tokens | 约 20.1 GiB | 约 21.7 GiB |

表中取画面理解和声音理解各 3 轮独立测试的结果。显存增量按 `nvidia-smi` 采样峰值减去加载前的占用（约 1.6 GiB）估算。全卡峰值包含桌面和其他程序，采样可能漏掉瞬时峰值。台词听写也用过同一个声音模型，表中只列声音理解的读数。

### 24 GB 和 16 GB 显卡的本地模型推荐

以下推荐来自模型资料和社区经验，假设用 llama.cpp 在单卡上分时加载画面和声音模型。**Afterimage 尚未在这两档显卡上实测。**

| 显存 | 画面理解 | 声音理解 | 台词听写（可选） |
| --- | --- | --- | --- |
| **24 GB** | [Qwen4-35B-A3B](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) · `UD-IQ4_XS` | [Qwen3-Omni-30B-A3B-Instruct](https://huggingface.co/ggml-org/Qwen3-Omni-30B-A3B-Instruct-GGUF) · `Q4_K_M` | 沿用声音模型 |
| **16 GB** | [Qwen3.5-9B](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF) · `Q8_0` | [Qwen2.5-Omni-7B](https://huggingface.co/ggml-org/Qwen2.5-Omni-7B-GGUF) · `Q8_0` | [Qwen3-ASR-1.7B](https://huggingface.co/ggml-org/Qwen3-ASR-1.7B-GGUF) · `Q8_0` |

请为各模型配好对应的多模态投影文件（`mmproj`）。24 GB 方案需将 Qwen4 的 Engram 表放在显存外，详见 [Unsloth 部署指南](https://unsloth.ai/docs/models/qwen4)。建议先用熟悉的短片做[小样本试跑](docs/models.md#第一次接入)，显存吃紧时也可以只把画面分析交给云端。

[自动化测试](docs/verification.md)使用合成素材和模拟服务。[角色外观检索](docs/characters.md)使用独立模型，显存占用另计。

## 哪些地方需要你判断

- **谁做了什么。** [角色检索](docs/characters.md)是可选功能，建索引需独立环境。可在导入时勾选自动索引，或从队列右键菜单给已分析的集数补建。你可以只确认一个感兴趣的角色，相似外观会作为候选返回。背影、遮挡和多人交错仍容易认错。即使名字和动作在同一条记录中，也可能隔着一次切镜。
- **画面、声音和字幕可能讲了不同的事。** 三路记录保留各自的来源和时间。需要原话时核对字幕和原声，需要动作细节时看分镜。回听、高清帧和逐帧连看需要原片。
- **资料留在哪里。** 默认目录是 `%LOCALAPPDATA%\Afterimage`，可另选作品保存位置。资料含私人图像、文字和文件路径。把结果交给外部 Agent 前，请了解它会把哪些内容传到哪里。反馈问题时请用合成示例，勿上传片源、资料库或密钥。

## 项目与许可

[演进与尝试](docs/story.md) · [测试方法](docs/verification.md) · [构建 Windows 版](docs/build.md) · [第三方组件](docs/third-party.md)

Copyright © 2026 Afterimage contributors. 项目按 [GNU GPL 第 3 版](LICENSE)（GPL-3.0-only）分发，不提供担保。模型权重、用户影片和第三方组件适用各自的许可。

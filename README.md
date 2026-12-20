# Afterimage

**和你的本地 Agent 聊电影、动画和剧集，随时回到原片核对。**

A local-first video analysis and retrieval tool for people and their AI agents. Windows x64 · 中文界面 · GPLv3

> 我看到第三集 12 分 30 秒。下雨那天，他一直站在人群外面吗？能找两个镜头对照一下吗？

Afterimage 把本机视频整理成带时间的画面、声音和字幕记录。你可以用自己的话找镜头，让 Agent 先读几条摘录，再打开分镜或回听原声。整季可以提前处理，讨论时只查这次明确看过的部分。

[Windows 下载与版本记录](https://github.com/tylerunchained-sketch/Afterimage/releases) · [为什么做这个项目](docs/story.md) · [使用手册](docs/guide.md) · [接入模型](docs/models.md) · [Agent Skill](skills/afterimage/SKILL.md)

![0.1.0 到 0.8.0，从原文时间线到按动作找镜头、逐帧核对和跨集角色候选。自动化测试从 31 项增至 249 项。](docs/progress.png)

**没有独立显卡也能用。** 可以只用云端 API 处理新片，也可以只在本机读文本字幕。使用自己的服务账户，资料库仍保存在本机。

## 第一次使用

1. **下载 Windows x64 版。** 在 Releases 的 Assets 中找 `Afterimage-0.8.0-windows-x64.zip`，完整解压到本机文件夹，双击 **Afterimage.exe**。保留同目录下的 `_internal` 和 `skills`。GitHub 自动生成的 **Source code** 是源码包，运行方式见[开发环境](docs/guide.md#另建开发环境)。
2. **先试一小段。** Windows 包已含 Python 运行环境。导入新片需要另装 [FFmpeg 和 FFprobe](https://ffmpeg.org/download.html#build-windows)，让两条命令在 PATH 可用。在 **模型设置** 分别给画面、声音和听写选择本机模型或云端 API。可以混用 OpenAI、DeepSeek、Gemini、千问、Groq 和[自定义服务](docs/models.md)，暂时不用的项目可以稍后补做。保存后点 **小样本试跑**。云端服务会收到对应的取样图片或原声片段。
3. **拖入视频，核对音轨和字幕。** 选“标准”，加入队列，点 **开始处理**。缺字幕时可以标记缺失继续。处理完，在 **影视资料** 填写 **本次看到**。看完两集填 `2`，第三集只看到 12 分 30 秒填 `3@12:30`。
4. **自己查，或接着聊。** 点 **找镜头** 试试“站在人群外面”。点左侧 **接入 Agent**，把指引交给可信的本地 Agent。进入新对话请重新说明作品名和进度。关闭面板和模型后，已有图文仍可查。

## 哪些地方需要你判断

- **谁做了什么。** [角色检索](docs/characters.md)是可选功能，建索引需独立环境。你可以只确认一个感兴趣的角色，相似外观会作为候选返回。背影、遮挡和多人交错仍容易认错。即使名字和动作在同一条记录中，也可能隔着一次切镜。
- **画面、声音和字幕可能讲了不同的事。** 三路记录保留各自的来源和时间。需要原话时核对字幕和原声，需要动作细节时看分镜。回听、高清帧和逐帧连看需要原片。
- **资料留在哪里。** 默认目录是 `%LOCALAPPDATA%\Afterimage`，可另选作品保存位置。资料含私人图像、文字和文件路径。把结果交给外部 Agent 前，请了解它会把哪些内容传到哪里。反馈问题时请用合成示例，勿上传片源、资料库或密钥。

## 项目与许可

[演进与尝试](docs/story.md) · [测试方法](docs/verification.md) · [构建 Windows 版](docs/build.md) · [第三方组件](docs/third-party.md)

Copyright © 2026 Afterimage contributors. 项目按 [GNU GPL 第 3 版](LICENSE)（GPL-3.0-only）分发，不提供担保。模型权重、用户影片和第三方组件适用各自的许可。

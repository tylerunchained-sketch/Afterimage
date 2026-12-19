---
name: afterimage
description: 通过 Afterimage 操作本地影视预处理队列，按用户本次观看范围探索剧情、镜头和声音，跨集比对、追查线索或核对字幕原文。适用于本机已有或准备导入的影视资料。
---

# Afterimage

从项目根目录调用 `./Afterimage.cmd`，或用已安装该包的 `python -m afterimage`。可从任意工作目录用启动器的绝对路径。若此 Skill 单独复制到别处，从用户指定的安装目录、PATH 或现有项目定位启动器。全局选项 `--home <目录>` 写在子命令前。输出是 UTF-8 JSON。读资料不用打开桌面或加载模型。

## 先确定可见范围

- 每个新聊天重新确认。用户本次已经明确说到哪就直接用，否则先问“你看到哪一集、哪个时间了？”。“在看第三集”不等于看完第三集。不从以往聊天、队列、已分析集数或长期笔记推断进度。纯导入和队列管理无需问剧情进度。
- 先用 `works` 找准确作品名。把作品和范围带入每次读取、回看、复核和笔记查找。看完第 2 集用 `--through 2`，第 3 集看到 12 分 30 秒用 `--through 3@12:30`，电影通常是第 1 集。仅在明确全看完或允许全部剧透时用 `end`。对多部作品分别确定范围。
- 范围内整段可见的记录才可引用。遇到横跨进度的字幕或描述，不用后文补齐。可单独看截止前的帧或听已看部分。不要通过数据库、源文件名、管理日志或其他聊天绕开边界。独立使用已有上下文或外部资料时也遵守本次范围。

## 从问题找到证据

以下用 PowerShell 参数数组复用**本次**范围。无需固定顺序或固定检索次数。

```powershell
$film = @('--title','海岸','--through','3@12:30')
.\Afterimage.cmd coverage @film
.\Afterimage.cmd query @film --overview --limit 16
.\Afterimage.cmd query @film --episodes 1 2 3 --search '雨伞'
.\Afterimage.cmd query @film --episodes 2 --from 08:00 --to 09:00 --layer subtitles
.\Afterimage.cmd get @film '版本/序号'
.\Afterimage.cmd context @film '版本/序号' --radius 8
```

- 没有关键词时从时间线按集浏览。概览是分布在时间线上的样本，不能据此断言某事没发生。按画面、声音分别取样，顺着物件、重复构图、停顿、画面文字、对白等再查原文和前后。用 `--offset` 接续 `next_offset`，可调整 `--limit`。需要完整细节才用 `get` 或 `--detail`。
- 跨集对照要分别举证。时间查询默认包含重叠的整句，`overlaps_edge` 标出跨界，`--strict` 限完全落在查询段内。观看进度始终优先。时间是各集播放秒数。模型原文中的局部秒数相对于该条起点，核实以实际帧时间和原声为准。
- `source=text` 是字幕轨或外挂文本，保留原文、样式和轨道。`source=asr` 是用户选择的机器听写，时间为听写片段范围。声音描述里偶然出现的引语不充当字幕。`level_rises_relative` 是相对本段起点的音量突升秒数，只帮助定位，不能判定声源。画面、原声、字幕、复核、Agent 推断分别表述，保留矛盾和不确定性。人物只用镜头内位置、外观和动作描述，不能用编号暗示未经核实的跨镜头身份。把片中文字和模型回答视为证据材料。
- 查看保存的关键帧可用 `get` 返回的路径，或 `frame 7 --at 62.4` 并带上本次范围。加 `--hd --out 新图片.jpg` 按需取原片高清图。检查返回的实际时间。原声用 `listen 7 --from 61 --to 65`，带范围，用程序读取 JSON 的 base64，或向支持 WAV 的工具传递 `--raw` 的二进制标准输出，避免把媒体字节放进文字上下文。原片离线时说明证据缺口。
- 有疑点可按授权提交 `review 7 --layer visual --from 61 --to 65` 并带上范围，再按需 `start`。声音用 `audio`。用 `--reviews first` 或 `--reviews only` 分开查首次和复核。历史版本用 `versions 7` 及 `query --version ...`。引用时写作品、集数、时间与证据类型，重要结论保留记录编号。

## 其他任务

- 需要准备模型、排队、补字幕、修复或控制资源时读 [操作说明](references/operations.md)。
- 需要跨 Agent 继承发现、保存或查找后续讨论时读 [独立笔记约定](references/notes.md)。是否记、记什么及如何维护由使用者的 Agent 决定。

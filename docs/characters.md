# 如何使用角色证据

**一张图只证明这一帧。** 在影视资料页选中画面记录，逐帧找到角色。点 **标角色**，在图里点出人物或动物的位置，填名字或选已有名字。保存后，**角色参考** 会标出位置、集数和原片时间。多次标记可积累不同角度。衣服、发型或体形相似时，仍应回看图和上下文。角度太偏、只有一只手、多人重叠时可以不标。撤回一条标记不会重写原图或模型观察。

角色名和用户纠错另存。后续对话需要重新确定观看范围。第 3 集才知道的名字，即使标在第 1 集的图上，回到第 1 集范围也不会搜到。同作品同名角色可自行加便于区分的称呼。

**本次看到** 填“看完”或 `end`，表示已看完整部作品。此时添加的名字默认也要整部看完才显示。只把第 1 集加进 Afterimage，并不能证明第 1 集就是大结局。若名字早已揭晓，可在标记时把 **名字最早可见** 改填 `1` 或 `1@12:30` 等进度。画面本身始终要在已看范围内才会展示。补充和纠错也可单独选最早可见进度。

## 聊到谁就认谁

先给 Agent 本次的观看范围，然后像平时一样谈作品。比如“我刚看完第三集。小鹿为什么一直在等车？” 如果还没有小鹿的照片，Agent 可以先查字幕里出现这个称呼的前后几秒，或按等车、站牌之类的线索找图。Agent 可以提出猜测，等你确认具体图片和位置后再记住它。没有字幕也可以查画面，找不到可以继续聊。

已建索引时，也能自己点 **影视资料 → 认识角色**。勾选同一个角色的几个角度，确认右侧金圈后统一填名。金圈指错人时，点击大图里的正确位置会移圈并勾选这一格，点确认才保存。只想先记一张也可以。名字最早可见的设置适用于这次勾选的全部图。点 **角色参考** 可逐条撤回。下次检索就会按剩下的参考图重算，不会修改原始画面文字。

左上角选已标过的名字，可在当前集数、时段内找相似图。输入字幕称呼或动作可以缩小范围。**回看这一刻** 定位到原记录里的这张取样。

- **建议补图** 会优先选有机会帮助找到其他镜头的角度，尽量避免重复的正脸。缩略图的 `+3` 表示确认后可能有助于再查 3 条记录。这个数只供挑图，实际有用的可能更少。没有新的角度也可以结束。
- 觉得某张里金圈指错人了，可在大图上点对位置再确认。明确知道圈里的人不是所选角色时，点 **排除这张**。可在同一页确认几张、排除几张，没把握的留空。核对名字和数量，保存后再翻页。要把所有勾选位置都排除，用 **排除勾选**。两类记录在 **角色参考** 中分开查看和撤回。
- **扩大范围** 会加入较弱的头部相似结果。**找弱线索** 单独列需要看图的候选，也能找到一些身体外观和相邻图提供的位置。只看到衣服时，后续补图可以请你确认另一张图中露出的脸。换装不会推翻清楚的脸，同一套制服也可能穿在不同人身上。

自动比较主要面向动画人物和真人。头部过小、只有背影、多人重叠、照片和镜像都可能干扰判断。动物、物件或看不清脸的角色仍可手动标记。无论有没有索引，都不用为了后台任务停下来认人。

## 本地 Agent 如何准备

这一步可选。它读取保存的关键帧，无需重看原片，也不改已有队列或模型设置。可以等正常队列结束再接着运行，无需中途认人。已有索引时，查看候选和改名用普通桌面或启动器即可。索引不会自动跟随队列更新，有新集数、复核或旧版本参考图时重复运行，只补尚未完成的部分。

建索引使用独立的 Python 环境。在本机验证过 Python 3.12、NumPy 2.5.5、Pillow 13.0.0 和 opencv-python-headless 5.1.0.95。除了单独用 `live` 和检查运动外，其余模型另用 onnxruntime 1.32.0 或 onnxruntime-gpu 1.32.0 二选一，所测 CUDA 环境安装的是 `onnxruntime-gpu[cuda,cudnn]`。普通桌面的依赖不变。模型、硬件选择和安装由本地 Agent 按用户授权处理，软件不下载模型、不访问云服务。权重不随源码分发。

以下是本版校准过的 ONNX 文件。加载时核对 [SHA-256 与处理方式](../afterimage/portrait_models.py)，避免把不同向量空间误当成同一套特征。可在本机另取文件名。

| 类型 | 检测文件 | 特征文件 |
| --- | --- | --- |
| animation | [DeepGHS head_detect_v2.0_n](https://huggingface.co/deepghs/anime_head_detection/blob/06604feee81983792a57c21081e539c0ae229833/head_detect_v2.0_n/model.onnx) | [AAR-AnimeReID FP16](https://huggingface.co/AARecords/AAR-AnimeReID/blob/54d72e989a04f6ab4e2acddab254196da1bcb8bc/fp16/model_fp16.onnx) |
| live | [OpenCV YuNet 2023mar](https://huggingface.co/opencv/face_detection_yunet/blob/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/face_detection_yunet_2023mar.onnx) | [OpenCV SFace 2021dec](https://huggingface.co/opencv/face_recognition_sface/blob/3d7082438a6e4551e840c9b2bb60b71e8da4b524/face_recognition_sface_2021dec.onnx) |
| live-arc（限研究） | [SCRFD 10G](https://huggingface.co/fal/AuraFace-v1/blob/af6d057c9b0ec4071d4c49c80e3539258798b609/scrfd_10g_bnkps.onnx) | [Buffalo L 的 w600k_r50](https://huggingface.co/ObiCat/obi-dance-buffalo-l/blob/6f18fdffdeab54c3dba589dcee5e9bc0c844561a/w600k_r50.onnx) |
| 动画附加人物框 | [DeepGHS person_detect_v0_n_yv11](https://huggingface.co/deepghs/real_person_detection/blob/acceb6d079dfbefcb86b7a88858024b1f41b722d/person_detect_v0_n_yv11/model.onnx) | 同上方 AAR-AnimeReID FP16 |
| 真人附加人物框 | 同上方人物定位文件 | [DINOv2 small ONNX](https://huggingface.co/Xenova/dinov2-small/blob/c2bb04a51fab207c420665f1946016107bffc701/onnx/model.onnx) |

请按各模型许可使用。特别是 `live-arc` 用到的 [InsightFace 预训练权重](https://github.com/deepinsight/insightface/blob/master/model_zoo/README.md) 只供非商业研究。这个组合需要显式选择才能建立。原 `live` 缓存会保留。查找时可以用 `--kind live` 限定原组合，自动选择时优先用有同模型参考和检测结果的组合。不同特征空间的向量不会互相比对。

在项目根目录调用。下例用本地自定路径，独立资料库需在命令名前加 `--home "资料库目录"`。先处理一小段，确认设备能用再补齐其余取样。

```powershell
$python = 'D:/Tools/portrait-env/Scripts/python.exe'
$work = @('--title','海岸','--through','3')
$model = @('--kind','animation','--detector','D:/Models/head.onnx','--encoder','D:/Models/aar.onnx','--device','cuda')
& $python -m afterimage index-portraits @work @model --episodes 1 --from 0 --to 30
if ($LASTEXITCODE -eq 0) {
    & $python -m afterimage index-portraits @work @model
}
.\Afterimage.cmd portraits @work --cue '小鹿' --limit 4 --out '附近候选.jpg'
.\Afterimage.cmd portraits @work --name '小鹿' --episodes 2 3 --words '等车'
.\Afterimage.cmd portraits @work --name '小鹿' --episodes 2 3 --words '站在站牌旁边' --scan --limit 12
```

已有头部索引也可以只加运动检查，或再加独立的人物框。下面沿用前例的动画模型，真人应换用上表对应的真人模型和身体特征文件。

```powershell
$body = @('--body-detector','D:/Models/person.onnx','--body-encoder','D:/Models/aar.onnx')
& $python -m afterimage index-portraits @work @model @body --motion
if ($LASTEXITCODE -ne 0) { throw '检查未完成的索引和图片' }
.\Afterimage.cmd portraits @work --name '小鹿' --suggest --limit 4 --out '小鹿补图.jpg'
.\Afterimage.cmd portraits @work --name '小鹿' --leads --neighbors --limit 4 --out '小鹿前后图.jpg'
```

- `animation` 和 `live-arc` 可用 `--device cpu` 或 `--device cuda`。原真人组合用 `--kind live --device cpu`。身体模型沿用所选设备。运动检查用 CPU。同一资料库的模型在用时，先等当前任务结束。前台命令中断后可以重试，已提交的小批次仍在。缺图计入 `unreadable` 并返回非零退出码。附加步骤的进度分列在 `body` 和 `motion`，后者按相邻图对计数。
- 如果已获准预处理整季，可仅在 `index-portraits` 用 `--all-imported` 替代 `--through`。只输出处理统计，不记录任何观看进度。读资料仍然要按本次范围传 `--through`。时间条件按各集原片秒，含起点不含终点。跨观看进度的整条记录不可用。
- 每张图的框和特征只存入本机索引库。作品资料盘离线时仍可读候选文字，回图或保存新标记时接回资料盘。迁移作品后复用本机索引。删除所属记录时同步删除对应缓存。独立备份保留图片和用户标记，恢复后可从图重建缓存。对照图是用户另存的文件，可能有剧透，勿放进版本控制或混用不同进度的旧图。

## 如何读结果

`portraits` 不传名字时优先展示清楚且外观有差别的位置，允许同一角色重复出现。用 `--cue` 找字幕或听写出现该词前后四秒内的画面，优先看部分自我介绍或招呼。没有字幕时可去掉此条件。用 `--words` 查画面记录。几种条件可以合用。

按名字查找时，每种外观独立取本次可见参考中的最佳角度。新增侧脸不会降低旧正脸的相似分。其他名字、同帧另一个位置、明确排除的相似图都可能使候选被挡下。直接比较头部时与其他名字或同帧次佳位置至少差 0.05。下表是头部单独匹配的余弦相似度门槛，不能换算成认对的概率。

| 类型 | 默认 | 扩大范围 | 强候选，另需至少 0.09 的差距 |
| --- | ---: | ---: | ---: |
| animation | 0.60 | 0.50 | 0.72 |
| live | 0.36 | 0.30 | 0.52 |
| live-arc | 0.28 | 0.21 | 0.48 |

- `similar`、`weak` 指头部相似。人物框与头部能一一对应时，身体外观可补充支持略低于默认门槛的头部。仅有外观相似时用 `appearance`，真人仅作弱线索。只有符合额外条件的动画人物框或短时连续位置才会以 `strength=supported` 进入默认结果。所有结果都要核对，含 `strong`。
- `continuity` 从已确认头部或直接相似的头部出发，在同一条记录内检查相邻两图。若有切镜提示、画面大幅改变、相邻间隔超过两秒或超出查找时间范围就停止。双向运动最多查四秒，身体位置和外观相符只补相邻一步。普通相似起点单靠衣着不能带出默认结果。若同时给出 `head_similarity`，表示候选图自己的头部也在扩大范围内，旁边一张有直接的头部匹配，两帧各自的最佳头部分数平均达到默认门槛，且人物框的位置和外观相互支持。切镜仍可能漏检。
- 用 `anchor.pick` 和 `pick` 回查起点与候选。`projected` 仅指运动估计位置，不能继续当起点。缓存只保存相邻图的几何对应和运动依据，不包含姓名。首遍和复核分别检查，不把同一秒的不同记录或不同模型的框串起来。
- 默认每条画面记录最多一个匹配时刻。按名字查时优先展示头部证据，指定画面词或字幕线索时先看线索匹配程度。`--all-frames` 可查更多，`--offset` 和 `--limit` 控制分页。`--wider`、`--suggest`、`--leads` 都要求指定名字，三者只选一种。`--suggest` 的 `gain` 估算新增角度可能帮助检索的其他记录数，同一条只计一次。`--leads` 仅列额外的弱线索。
- `reference_use` 分列能用头部的图、仅能用身体的图和没有匹配到可用位置的图。`check_angles` 提示某个角度跟其他参考差别很大，可核对是否混入另一个人。多个框重叠时可能无法使用点位。只点衣服不会替你确认脸。查原有参考用 `cast`，排除记录单独用 `cast --excluded`。

每项的 `ref`、`at`、`pick` 分别指向记录、确切帧时间和图号。`box` 是左上到右下的归一化范围，`point` 是框中心。用 `--out` 保存带编号的候选图，再按当次输出中的位置确认。对照图第 2 格可能来自某条记录的第 5 张，保存用这条记录的 `mark --pick 5` 或准确的 `--at`。别用对照图格号当作记录内的图号。

`--neighbors --out` 让每行中间显示一张编号图，左右附同一记录内、同一查找时间范围、没有切镜提示隔开的前后图。两侧可能为空。只对编号图保存标记。用户明确要求记住“这位不是小鹿”时，给相同的 `mark` 命令加 `--exclude`。按 `cast` 或 `cast --excluded` 返回的 `ref` 和 `key` 执行 `unmark` 即可撤回。排除只针对指定名字，不给画面中其他人命名。

只按人名检索会漏掉没有识别出来的画面。按名字加 `--words` 普通或扩大检索且不限定字幕时，另看 `unresolved`。这些记录匹配画面词，但本次没有对应人像或已确认的位置。没有索引时也能查。用 `unresolved_next_offset` 的值传给 `--offset` 继续查。先前称作“小鹿”的人转身后仍可能被描述成“黑发少年”。从动作、走位和连续画面查证，既不能凭描述变化断定换人，也不能把所有黑发少年替换成小鹿。

`text` 优先取对应图号的文字行，无法对齐时取整条开头。文字可能缺少主语、引用前图或跨镜头。字幕线索在 `subtitle` 中单列，已有的核对意见在 `user_check` 中单列。侧脸、背影、抬手时可能看不清人，回查前后几秒常能找到更清楚的角度。确认有无切镜、谁在画面哪一侧，再讨论谁做了什么。

### 按问题快速查找

`portraits --scan` 需要同时指定 `--name` 和 `--words`。它在画面词命中的记录里，先取一条有用户确认或默认人物候选的记录，再按画面词相关程度取一条尚未列出的记录，交替到一页填满。一边没有了就从另一边补。按 `ref` 去重后共用 `--limit`，把 `next_offset` 传给 `--offset` 翻页。没有可用参考或索引时，仍能查画面词和范围内的手工标记。

短摘录的 `status` 中，`confirmed` 表示用户标过该位置，`strong` 是强候选，`similar`、`appearance` 和 `continuity` 保留各自的来源。`lead` 汇总需要回看的弱线索。`unresolved` 只匹配了画面词，给出记录起点 `start`。其他项的 `portrait_at` 是人物线索所在的取样时刻。摘录从整条画面描述中选取，可能在另一帧，甚至是另一个人的动作。用 `board` 看整条 `ref`，必要时对照相邻图或用 `sequence` 查动作前后。

短摘录只用于挑选回看位置，不含标记所需的图号和点位。字幕、扩大范围、补图、单查弱线索、逐帧列举和生成对照图用普通查询分开执行。

## 能从参考图得出什么

动画角色的衣着、发型、身体轮廓与动作连续性都有用。已有研究用跟踪收集同一风格的样本，针对具体动画调整表示，见 [CAST](https://arxiv.org/abs/2201.07619)。真人影视里，首次出现、第一次能认出和名字被说出口也可能相隔很远，参见 [Oxford StreamCast](https://www.robots.ox.ac.uk/~vgg/research/StreamCast/)。

动物个体可以通过花纹、体态等线索比较。[WildlifeReID-10k](https://arxiv.org/abs/2406.09211) 研究的是真实动物。手绘角色可能只有几条相同的线条，仍需另测。自行用上次的猜测扩充参考图，错误会沿后续镜头积累，[Re:Cognize](https://arxiv.org/abs/2609.34032) 讨论了漫画场景中的这个问题。

软件只将用户确认过的图和位置放进角色参考。Agent 可以按名字检索，查看多角度参照，说明外观吻合或冲突的依据。相似候选不持久保存身份，也不分配未确认的跨镜头人物编号。声音、字幕和首次观察始终独立。

## 验证自动识别的条件

先留出没出现在图库里的角色、只有背影或局部的镜头，再交换参考图顺序和角度。分别统计认对、认错、无法判断、对未收录角色乱猜，以及每个新角色需要多少次人工标记。动画、真人和动物应分开报告。只有可重复的结果足以支持用途时，再考虑自动提出候选。评分时不要用仅有一位候选的同镜头近邻帧代替跨镜头测试。

交换参考图时，名字随照片一起移动，待判断的图保持不变。若上次选第一张，这次仍选第一张，实际指向的角色就变了。也可能上次说有人、这次说没有。顺序不应决定身份。即便两次给出相同答案，也要另查它们是否一起认错。测耗时要包含二次确认，测覆盖要计入拒答和无法解析的输出。

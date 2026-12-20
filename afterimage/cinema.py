"""Rank existing observations by visible film-language clues, without calling a model."""
from __future__ import annotations

import math
import re
from collections import Counter
from itertools import pairwise

from . import reader

SHIFTS = {"any": "任意方向", "horizontal": "横移", "vertical": "竖移",
          "left": "向左", "right": "向右", "up": "向上", "down": "向下"}

# Search vocabulary and what actually counts as a clue in an observation. A close face
# alone is no evidence of distortion. A person's gaze is not the camera's angle.
_FOCUS = r"(?<!视线)(?<!目光)(?<!视线的)(?<!目光的)(?<!视觉)(?<!注意力)焦点"
_FOCUS_QUERY = (r"[拉转换移]焦(?!距|段)|焦点.{0,8}[转移变换跑到]|对焦.{0,4}[到转换]|从虚|变得?清楚|"
         r"清[晰楚]起来|由实到虚|景深变化|从糊|从模糊|(?:变|转)(?:为|得|成)?(?:虚|模糊|失焦|清晰)")
_CUES = {
    "特写": (r"特写|怼|贴脸|很近|脸很大|占满|满屏|大脸|贴近|切近|脸占|贴着脸", r"特写|占满|充满画面|占据.{0,6}(?:大半|大部分|整个)|仅露出.{0,8}眼"),
    "远景": (r"全景|远景|很远|切远|人.{0,5}(?:很小|好小|极小|小小|小得|一点)|从远", r"远景|全景|人.{0,5}(?:很小|极小|微小|很远|如点)|远处.{0,8}人|人影|远方.{0,8}人"),
    "俯拍": (r"俯拍|俯视|俯角|鸟瞰|从上|往下拍|上方拍|高处.{0,5}看|头顶往下|高机位|顶拍", r"俯拍|俯角|鸟瞰|顶拍|高(?:角度|机位)|俯视(?:视角|角度|镜头|构图|拍摄)|从上往下拍"),
    "仰拍": (r"仰拍|仰视|仰角|从下|往上拍|低处|低角度|低机位|贴地", r"仰拍|仰角|低(?:角度|机位)|仰视(?:视角|角度|镜头|构图|拍摄)|从下往上拍"),
    "全身": (r"全身|从头到脚", r"全身|从头到脚"),
    "中景": (r"半身|中景", r"中景|中近景|半身|腰部以上|胸部以上"),
    "虚实": (r"景深|模糊|焦点|虚[的化掉实]|虚得|散景|对焦|失焦|糊成|清晰|一虚一实|一实一虚|变得?虚|清楚起来",
           r"虚化|散景|失焦|焦外|景深|" + _FOCUS + r"|[前背]景.{0,9}模糊|对焦|虚实"),
    "焦点转移": (_FOCUS_QUERY, r"[拉转换移]焦(?!距|段)|" + _FOCUS + r"(?:发生|随之|逐渐|慢慢|开始|突然|快速|也|又|已)*"
             r"(?:转[向移至到]|移[向至到动]|变化|切换|换[到至]|[从由][^，。；,\n]{1,20}(?:到|至|转[移向]|移向))|对焦.{0,3}[到转]"),
    "清晰度变化": (_FOCUS_QUERY, (r"[从由](?:模糊|失焦|清晰|虚|糊|实).{0,6}(?:清|实|虚|模糊)|"
                           r"(?:逐渐|渐渐|变[得为成]?|转[为成])(?:清晰|清楚|模糊|虚化|失焦)")),
    "过肩": (r"过肩|越肩|肩膀.{0,4}看", r"过肩|越肩|前景.{0,27}(?:肩|背对|后脑)|(?:肩膀|后脑).{0,8}前景"),
    "叠化": (r"叠化|叠在一起|叠印|淡[入出]|重[叠合]", r"叠化|叠印|淡[入出]|叠加|半透明|渐隐"),
    "透视线索": (r"广角|畸变|透视|近大远小|变形|拉伸|鱼眼", r"透视|近大远小|畸变|比例夸张|夸张.{0,5}(?:放大|缩小|变形)|鱼眼|广角|扭曲|拉伸"),
    "前后景": (r"近大远小|前[面景方边].{0,12}后[面景方边]|一前一后|纵深|景深|层次|伸向镜头|冲.{0,3}镜头|压过来|透视|汇向|消失点",
           r"前景.{0,42}(?:远处|背景|远景|中景|占据)|占据.{0,12}前景|伸向镜头|指向镜头|直指镜头|汇聚.{0,6}地平线|消失点"),
    "近处突出": (r"伸向镜头|冲向|压过来|扑面|特别大|近大远小|巨大|夸张透视|广角|贴脸",
             r"占据.{0,9}前景|(?:前景|近处).{0,6}(?:巨大|硕大|大面积)|(?:伸向|直指|扑向)镜头|显得(?:巨大|很大|特别大)|几乎占满|大特写"),
    "同框": (r"两人|两个[人男女]|双人|俩人|并排|一上一下|并在一起|多人|同框", r"两(?:人|[名个].{0,5}[人男女孩子生])|双人|二人|多人|多名|并排|另一[位名]|两侧各|同框"),
    "眼部状态": (r"眼睛|眼神|睁|眨|闭眼", r"圆睁|睁[大眼]|眨眼|眼睑|眼睛.{0,3}(?:睁|闭)|双眼.{0,3}(?:睁|闭)|闭眼"),
    "睁眼": (r"睁|瞪", r"睁[开大眼]|圆睁|瞪|眼.{0,3}张开"),
    "闭眼": (r"闭眼|闭上|合眼|眨|眼.{0,4}闭", r"眨眼|闭.{0,3}眼|眼.{0,3}(?:闭|合拢|合上)"),
    "张嘴": (r"大喊|大叫|喊叫|张嘴|[嘴口].{0,5}张", r"张.{0,3}嘴|(?:嘴|口部|双唇|唇部).{0,5}(?:开|张)"),
    "笑容": (r"笑|嘴角.{0,3}扬", r"笑|嘴角.{0,5}(?:扬|翘)"),
    "低头": (r"低[下了着过]*头|往下看|向下看|低眼|垂眼|看向下",
           r"[低垂][下了着过]*头|(?<!镜)头部?[^，。\s]{0,3}(?:下垂|低)|(?:视线|目光|眼神).{0,5}(?:向下|下垂|低垂|垂下)"),
    "抬头": (r"仰头|抬头|头.{0,4}抬|抬起头|抬.{0,2}眼|往上看", r"抬.{0,2}[眼头脸]|抬起视线|仰头|视线向上|头部.{0,4}(?:抬|仰|上扬)"),
    "转身": (r"转身|转了个身|转背|转到背(?!景)|背过身", r"转身|背对|转向|背部朝|身体.{0,4}转"),
    "转头": (r"回头|转.{0,3}[头脸]|扭头", r"回头|[扭转].{0,3}[头脸]|[头脸].{0,4}[扭转]"),
    "起身": (r"起身|站起|站了起来|直起", r"起身|站起|直起|站立|起立"),
    "坐姿": (r"坐|瘫在", r"坐(?:在|着|姿|于|下|到|起)|[围端斜盘落]坐"),
    "躺卧": (r"躺|[侧仰俯平]卧|床上", r"躺|[侧仰俯平]卧|卧[在于]"),
    "俯身": (r"弯腰|俯身|前倾|靠过来|探身", r"弯腰|前倾|俯身|探身|躬身|前探"),
    "仰身": (r"仰身|后仰|往后靠|向后靠|向后倒", r"向后[倚靠]|后仰|后倾"),
    "皱眉": (r"皱.{0,3}眉|眉.{0,3}皱|眉头|蹙眉", r"皱.{0,3}眉|眉.{0,4}(?:皱|锁|蹙|紧)|蹙眉"),
    "人群": (r"人群|一群人|一堆人|好多人|很多人|一大群人", r"人群|多人|(?:一群|一大群|大量|大批|许多|密集).{0,4}人"),
    "正面": (r"正面|正脸|迎面|冲着镜头|面对镜头", r"正面|正脸|正对(?:镜头|画面)|面(?:对|向)镜头"),
    "左侧": (r"左[边面侧方端]|靠左|画左", r"左[边面侧端方]|偏左|靠左"),
    "右侧": (r"右[边面侧方端]|靠右|画右", r"右[边面侧端方]|偏右|靠右"),
    "侧面": (r"侧脸|侧面|半张脸", r"侧脸|侧面|半张脸|脸部侧|侧颜"),
    "背面": (r"后脑|背影|背对|身后拍", r"后脑|背影|背对|背面|背部朝"),
    "画面边缘": (r"挤在|边缘|靠[左右]|贴边", r"边缘|靠[左右]|画面[左右][侧边]"),
    "手部前景": (r"手.{0,8}(?:镜头|前景|特别大|很大|放大)|前景.{0,6}手",
                r"手[掌指臂]?[^，。；,\n]{0,12}(?:前景|[向对指]镜头|巨大|占据画面)|(?:前景|伸向镜头)[^，。；,\n]{0,10}手"),
    "遮挡": (r"遮|挡|框住|框中框|隔着|窥视|透过|裁切", r"遮挡|挡住|遮住|框住|框中框|透过|隔着|裁切|露出部分|(?:栏杆|铁网|窗框|树枝|门框)(?:的)?后"),
    "倾斜": (r"倾斜|歪|斜着|斜线|对角线|斜的|失衡", r"倾斜|对角|斜向|斜线|歪斜"),
    "光影": (r"光影|明暗|亮光|一点光|逆光|剪影|暗处|强光|反差|光斑", r"剪影|逆光|背光|暗部|暗处|暗色|强光|强烈.{0,5}反差|阴影|光斑|光源|光线.{0,4}(?:暗|亮)|明暗"),
    "影子": (r"影子|投影|黑影|阴影", r"阴影|影子|投影|黑影|暗影|剪影"),
    "逆光": (r"逆光|剪影|背光|勾.{0,4}边|轮廓光", r"逆光|背光|剪影|轮廓光|光.{0,6}勾勒"),
    "反光": (r"反光|倒影|映出|反射|光.{0,6}[闪扫]|光晕|光斑", r"反光|倒影|反射|映出|光斑|光晕|光芒|闪烁|眩光"),
    "亮点": (r"点光|光斑|一点.{0,4}光|反光|亮点|亮灯|小灯|灯光|几盏|光点|圆灯", r"灯光|[亮光]点|点状|光斑|光晕|亮斑|反光|路灯|小灯|散景|闪烁"),
    "暗处": (r"极暗|暗处|暗暗|昏暗|很黑|黑暗|夜里|夜景|晚上|夜晚|夜间|低光|黑漆|微光|大[片面].{0,3}黑",
           r"极暗|暗处|昏暗|黑暗|夜[间景晚色里]|低光|阴暗|黑色背景|背景.{0,5}暗|光线.{0,4}暗"),
    "暖色": (r"暖[光调色黄橙]|暖暖", r"暖[色黄光调]|色调偏暖|橙色光|橙黄|温暖"),
    "冷色": (r"冷[光调色蓝]|蓝调|偏蓝", r"冷[色光蓝调]|蓝色光|色调偏冷|青蓝|偏蓝"),
    "留白": (r"留白|空旷|空荡|一大片|空镜|负空间", r"留白|空旷|空无一人|大(?:片|面积)|纯.{0,3}背景|无人|空镜"),
    "对称": (r"对称|正中|居中", r"居中|正中央|对称|画面中心"),
    "肢体姿态": (r"动作|夸张动作|姿势|跑|冲向|伸手|扑|张力", r"张开|紧握|前倾|后仰|伸出|伸直|高举|跃|猛|奔跑|冲向|转身|蹲下|仰起"),
    "面部反应": (r"表情|紧张|压迫|冲击|反应|眼神|神情|张力|汗", r"闭眼|睁大|圆睁|眼睑|紧闭|汗珠|瞳孔|眉头|嘴角|咬牙|嘴.{0,3}张大"),
    "切换": (r"切到|突然切|切近|切远|切成|切黑|反打|跳切|切镜|剪辑", r"切换|硬切|反打|切至|切到|跳切|转为.{0,4}(?:近景|特写|远景)"),
    "流汗": (r"汗", r"汗珠|汗水|汗滴|出汗|冒汗|满头汗|汗液"),
    "并列": (r"并在一起|并排|肩并肩|并肩|一排", r"并排|并肩|并列|一排|肩并肩|紧挨"),
    "固定构图": (r"不动|静止|固定|停住", r"固定镜头|静止|固定构图|构图.{0,6}不变|机位固定|无明显变化"),
    "变大": (r"变大|放大|越[来走靠]越近|扑面|冲了过来|迎面|猛推", r"变大|[增扩放]大|占比.{0,5}增|靠近镜头|向镜头.{0,6}[冲来移]|推近|镜头拉近"),
    "变小": (r"缩[成小]|变小|越来越小|越[来走飞]越远|朝远处|走远|向远处", r"变小|缩小|减小|远离|向.{0,4}远处|占比.{0,3}[降低缩]|拉远|向.{0,4}深处"),
    "出画": (r"离[开场]|出画|消失|移出|走开|走出|看不见", r"出画|离开|走[出开]|移出|消失|退出|不再可见|不再出现"),
    "接近": (r"两.{0,5}很近|凑|贴在一起|挨着|靠近|逼近|面对面", r"靠近|紧邻|紧挨|逼近|相抵|面对面|极近|贴近|相对而立"),
    "拳头": (r"拳", r"拳头|握拳|拳击|拳打"),
    "拥抱": (r"拥抱|相拥|抱在一起|抱住|搂在一起", r"拥抱|相拥|抱在一起|抱住|搂住|相互搂"),
    "天空": (r"天空|蓝天|白云|乌云", r"天空|蓝天|白云|乌云|云层"),
    "鸟类": (r"鸟(?!瞰)", r"鸟(?!瞰)|鹦鹉|乌鸦|麻雀|海鸥|鸽子|老鹰"),
    "画面移动": (r"镜头.{0,3}[推拉摇移跟]|猛推|推到|推进|拉远|推近|跟拍|跟随|运镜",
             r"镜头(?:缓慢|快速|向[左右前后]|突然)?(?:推进|拉[远近]|摇|移动|跟[拍随])|拉远|推近|跟拍|跟随镜头|移镜|镜头.{0,4}移[向动]"),
}
for _variants in ("人行横道|斑马线", "栏杆|护栏|围栏", "汽车|小车|轿车|车辆", "自行车|单车|脚踏车",
                  "楼梯|阶梯|台阶|上下楼", "走廊|过道|通道|长廊", "建筑|大楼|楼房|房子", "雨伞|打伞|撑伞",
                  "孩子|小孩|儿童|小朋友|小男孩|小女孩|幼童", "老人|老太|老头|老年|年长|上了年纪",
                  "眼泪|泪水|泪痕|流泪|落泪", "牵手|拉手|手拉手|牵着手|手牵手"):
    _CUES[_variants.partition("|")[0]] = (_variants, _variants)

_TRANSITION = re.compile(r"随后|然后|接着|之后|接下来|后来|突然(?=变|到|切)|切[至到回入]|反打|转[入到为]|"
                         r"(?<!不)再(?=切|看|拉|推|从|变|往|正|到)|(?=切近|切远)")
_COLOR = re.compile(r"([黑白灰红蓝绿棕紫金黄橙粉])(?:色的?|的)?(?:[长短]?袖|上|[长短]|大|衬)?(衣|服|装|衫|外套|头发|发(?!光)|裤|裙|帽|灯|光)")
_TOKENS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+|[\u3040-\u30ff]+")
_SKIP = {"画面", "镜头", "一个", "人物", "就是", "夸张", "特别", "非常", "这个", "那个", "里面", "好像",
         "感觉", "时候", "动画", "有人", "的是", "的人", "明显", "最后", "前面", "后面", "背景", "前景"}
_FILL = re.compile(r"镜头|画面|一个|好像|一下|突然|觉得|给人|非常|特别|有点|像是|然后|时候|这样|那里|"
                   r"一直|几乎|之后|之前|旁边|只有|那种|记得|这里|后来|最后|一条|一张|随后|"
                   r"[在了的得和是一着很把看他她你我有就像又那这向从比到往与被也上下过来才个让都好]")


_NEGATIVE = re.compile(r"(?:没有|并无|未见|看不出|未发现|未出现|未发生|未检测到|无(?!明显变化|人|光|字))"
                       r"(?=[^，。；,\n]{0,24}(?:畸变|透视|广角|变形|夸张|遮挡|切换|运镜|特写|仰拍|俯拍|移动|倾斜|"
                       r"虚化|失焦|[拉转换移]焦(?!距|段)|焦点.{0,4}(?:转移|变化|切换|移动)|过肩|叠化|反光|逆光|出画|拥抱|牵手))"
                       r"[^，。；,\n]*")
_LONG = re.compile(r"长镜头|一镜到底|(?:一直|很久)?(?:不切|没切)(?:镜头)?|长时间|持续很久")


def _clues(text):
    cues = {k: re.compile(p) for k, (q, p) in _CUES.items() if re.search(q, text)}
    # Match a short description such as 红灯 against 红色行人信号灯 in the same clause.
    for tone, noun in _COLOR.findall(text):
        if noun in ("衣", "服", "装", "衫", "外套"):
            kind, words = "衣", r"衣|服|装|衫|袍|外套|夹克"
        elif "发" in noun:
            kind, words = "发", r"发(?!出|光|生|现)"
        elif noun in ("光", "灯"):
            kind, words = "光", r"灯|光"
        else:
            kind = words = noun
        cues[tone + kind] = re.compile(tone + r"[^，。；,\n黑白灰红蓝绿棕紫金黄橙粉发衣衫服]{0,5}(?:" + words + ")")
    return cues


def _terms(words):
    tokens = set()
    for word in _TOKENS.findall(_FILL.sub(" ", words)):
        if word.isascii() or len(word) <= 2:
            tokens.add(word)
        else:
            tokens.update(word[i:i+2] for i in range(len(word)-1))
    # Rare single characters can still find a prop when the model uses a compound noun.
    tokens.update(re.findall(r"[\u3400-\u9fff]", _FILL.sub("", words)))
    return tokens - _SKIP


def _adjacent(matches):
    """Only use rows the reader already returned. Do not join through a gap or a different run."""
    candidates = {m[0]["ref"]: m for m in matches}
    for m in matches:
        item = m[0]
        version, n = reader._ref(item["ref"])
        other = candidates.get(f"{version}/{n+1}")
        if other and abs(item["end"] - other[0]["start"]) <= .0001:
            yield m, other


def _sequence(scene, adjacent, strength, threshold):
    parts = _TRANSITION.split(scene, maxsplit=1)
    if len(parts) != 2:
        return {}
    left, right = (_clues(part).keys() - {"切换"} for part in parts)
    before, after = map(_terms, parts)
    first, second = (left - right, before - after), (right - left, after - before)
    if not any(first) or not any(second):
        return {}

    def evidence(m, other, wanted):
        # Require a distinct clue for each part, in the requested order.
        return strength((m[1].keys() - other[1].keys()) & wanted[0], (m[2] - other[2]) & wanted[1])

    links = {}
    for m, other in adjacent:
        a = evidence(m, other, first)
        b = evidence(other, m, second)
        if min(a, b) >= threshold:
            links[m[0]["ref"]] = (.75 * (b + min(a, b)), other)
    return links


def _excerpt(body, anchors, size):
    # Prefer a passage containing several clues. Do not splice different shots into a new claim.
    if len(body) <= size + 2:
        return body
    pos = [n for n in (body.find(word) for word in anchors) if n >= 0]
    margin = size // 6
    left = max(pos, key=lambda a: sum(a <= b < a+size-margin for b in pos), default=0)
    left = min(max(0, left-margin), len(body)-size)
    return ("…" if left else "") + body[left:left+size] + ("…" if left+size < len(body) else "")


def find(db, scope, words, *, limit=8, offset=0, scan=False, shift=None, cancel=None, **filters):
    """Match only the same text and annotations available to this scoped reader."""
    words = words.strip().casefold()
    if shift is not None and shift not in SHIFTS:
        raise ValueError("请选择画面内容位移的方向")
    if not (words or shift) or limit is not None and limit < 1 or offset < 0:
        raise ValueError("请描述想找的画面，并检查起点和每页数量")
    duration = bool(_LONG.search(words))
    scene = _LONG.sub(" ", words)
    cues = _clues(scene)
    terms = _terms(scene)
    freq, matches = Counter(), []
    total = 0
    for item in reader.query(db, scope, layer="visual", notes=True, stream=True, **filters):
        if item.get("gap"):
            continue
        total += 1
        # Keep quotations intact but don't turn a negated feature into a positive hit.
        text = _NEGATIVE.sub(" ", item["text"].casefold())
        sentences = text.replace("。", "\n")
        found = {key: m[0] for key, expr in cues.items() if (m := expr.search(sentences))}
        if "切换" in cues and item.get("cuts") and "切换" not in found:
            found["切换"] = "取样提示"
        keys = {t for t in terms if t in text}
        names = {role["name"] for role in item.get("characters", ()) if role["name"].casefold() in words}
        if not (found or keys or names or words in text or duration):
            continue
        if duration:
            edges = [item["start"], *item.get("cuts", ()), item["end"]]
            item["sample_span"] = round(max(b-a for a, b in pairwise(edges)), 3)
        freq.update(keys)
        freq.update(("cue", name) for name in found)
        matches.append((item, found, keys, names, words in text))
    weights = {t: math.log((total+1)/(n+.5)) for t, n in freq.items()}
    common = {t for t in terms if len(t) == 1 and t != words and weights.get(t, 0) < 1.15}
    for _, _, keys, _, _ in matches:
        keys.difference_update(common)
    matches = [m for m in matches if any(m[1:]) or duration]

    def strength(clues, tokens):
        return (sum(1 + weights["cue", name] for name in sorted(clues))
                + sum(min(5., weights[t]) * (.6 if len(t) == 1 else 1) for t in sorted(tokens)))

    # Suppress chance overlaps without excluding distinctive words in a tiny collection.
    adjacent = list(_adjacent(matches))
    links = _sequence(scene, adjacent, strength, min(1.55, math.log((total + 1) / 1.5)))

    def score(match):
        item, found, keys, names, exact = match
        # Very long descriptions accumulate incidental matches, especially on short questions.
        length = max(1., len(item["text"]) / 130) ** .2
        return (8*exact + 5*len(names) + strength(found, keys) / length
                + math.log1p(item.get("sample_span", 0)) + links.get(item["ref"], (0,))[0])

    def present(match, size):
        item, found, keys, names, _ = match
        keys = sorted(keys, key=lambda t: (-len(t), -weights[t], t))
        item = {**item, "text": _excerpt(item["text"], [*found.values(), *keys], size)}
        if scan:
            # Keep timestamps, reader-visible caveats and corrections even in the short form.
            return {k: v for k, v in item.items() if k not in ("layer", "cuts", "changes", "first_version", "reason")}
        primary = [*found, *sorted(names), *(k for k in keys if len(k) > 1)]
        item["matched"] = list(dict.fromkeys(primary or keys))[:8]
        missed = [name for name in cues if name not in found]
        if missed:
            item["unconfirmed"] = missed
        return item

    scores = {m[0]["ref"]: score(m) for m in matches}
    # A scene can straddle an arbitrary record boundary. Only the weaker score
    # contributes, once, without importing the other row's claims or chaining boosts.
    support = Counter()
    if not duration and len(terms) + len(cues) >= 3:
        for left, right in adjacent:
            a, b = left[0]["ref"], right[0]["ref"]
            value = .85 * min(scores[a], scores[b])
            support[a] = max(support[a], value)
            support[b] = max(support[b], value)
    matches.sort(key=lambda m: scores[m[0]["ref"]] + support[m[0]["ref"]], reverse=True)
    if (scan or shift) and links:
        # Show each source only once in compact or displacement results.
        unique = {}
        for match in matches:
            ref = match[0]["ref"]
            unique[ref] = match
            if ref in links:
                other = links[ref][1]
                unique[other[0]["ref"]] = other
        matches = list(unique.values())
    if shift:
        from . import movement
        if not words:
            matches.sort(key=lambda m: bool(movement.CREDITS.search(m[0]["text"])))
        candidates = (present(m, 54 if scan else 144) for m in matches)
        return movement.select(db, scope, candidates, shift, offset, limit,
                               start=filters.get("start", 0.), end=filters.get("end"), cancel=cancel)
    if limit is None:
        limit = len(matches)
    page = matches[offset:offset+limit]
    if scan:
        return {"items": [present(match, 54) for match in page],
                "next_offset": offset+limit if len(matches) > offset+limit else None,
                "notice": "仅供定位。每条是单独记录的短摘录，按相关程度排列。可能省略人物、否定或切换，用 get 或 board 核实。"}
    items = []
    for match in page:
        link = links.get(match[0]["ref"])
        item = present(match, 78 if link else 144)
        if link:
            item["next_shot"] = present(link[1], 78)
        items.append(item)
    notice = "matched 列出检索提示。不同词可能来自不同镜头，需看图核实构图、动作和前后关系。"
    if links:
        notice += "next_shot 是含后半句线索的相邻记录，不保证发生了切换或人物相同。"
    if duration:
        notice += "sample_span 为单条记录中未标出切换的最长秒数，不能据此认定长镜头。"
    return {"items": items, "next_offset": offset+limit if len(matches) > offset+limit else None, "notice": notice}

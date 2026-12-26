"""Explicit OpenAI-compatible endpoints or one process owned by this worker."""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import socket
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import api_keys, providers
from . import library as lib
from .runtime import Child, Meter

_GROUNDING = (
        "把这些取样帧按镜头写成中文视觉观察。只使用图中可以逐项核实的信息。"
        "先写前景对画面的分割和遮挡，用形状、颜色、位置、粗细和朝向描述看不到全貌的部分。"
        "再描述中景和背景的可见物件和排列。写清人物衣着、身体位置、姿态、视线、短暂表情及可见动作变化。"
        "分不清用途就只写外观，不根据局部猜整个物件或场所。不解释画外环境、声音和情节。"
        "每次用镜头内位置或衣着区分人，不编号、不认人。不补全遮挡处或未采到的过程。")

PROMPTS = {
    "visual": (_GROUNDING +
        "相同构图合并，别逐帧重复。分行写「画面」「画面文字」「标签」。字迹清楚才抄原字，"
        "标签只从上文直接摘取。重要模糊细节另列「需复核」和位置。"),
    "audio": (
        "你是影视原声记录员。只依据此段音频，按先后用中文记录实际听到的声音。"
        "留意人声交替、语调、笑声、呼吸、重叠、停顿、细小音效、环境声和配乐的进入与离开。"
        "听到什么写什么，细微也保留。区分听感和不确定的声源，不猜身份、场景或剧情。"
        "不听写或引用台词。不要因为很轻就认定静音。不要写前言。"
        "确有影响理解的疑点，另写「需复核」并注明听不清之处。"),
    "asr": (
        "按顺序逐字听写这段原声中的话，保留原语言、停顿、犹豫和说到一半的词。"
        "不翻译、不猜人名、不补全。听不清写[听不清]，无可辨人声写[无人声]。只输出听写。"),
}


class ModelError(RuntimeError):
    pass


class LocalModelUnavailable(ValueError):
    """A shared local dependency cannot be opened. Retrying every clip cannot fix it."""


_STORY = (
    "按镜头写简洁的中文观影笔记，读者看不到图片。每镜先概括主要人物或物件、景别、朝向和发生的变化。再补充能帮助理解的视线、微表情、手势、人与物的接触、衣着、环境与构图光色。"
    "对照每张图，注意上一张未露出而下一张露出的部分。看得出是人或常见物就用自然称呼。遮挡物看不全时只写颜色、形状和位置，勿猜场所、用途、画外环境或遮挡处。"
    "每镜只用外观或位置指人，不命名、不编号、不猜测身份、动机、声音或帧间动作。合并静止帧。"
    "有清楚原字才写「画面文字」。仅当放大或密取样可能补足关键动作、表情或文字时另列「需复核：第几图＋疑点」。不写空项和标签。")

_MOTION = ("按时间写简短中文视觉记录，供没有图片的读者还原镜头。先区分切换和同一构图内的变化。每个镜头写清景别、主体在画面的哪一侧、衣着和朝向。"
           "逐图对比人物的目光、眼睑、嘴、手、接触点、被挡住或新露出的部分。变化要写明先前、变化时和最后的可见状态。静止内容只写一次。"
           "留意小物、前后景、文字增减和光色。分不清的东西只写外观与位置，不能靠姿势猜所持物或由局部推断地点。不要补写画外、动机、声音、名字或未采到的动作。"
           "用镜头内外观指人，不认人、不编号。只抄清晰的「画面文字」。仅把高清或追加取样可能看清的关键动作、表情或文字列为「需复核：第几图＋具体疑点」，不列空项或标签。")
_ANIMATION = ("这是动画。用普通观众熟悉的称呼描述画中的人物和物件，保留角色有辨识度的发型、衣着，"
              "留意短暂反应、停顿与画风变化。不要把五官或头发拆成几何形状。")

VISUAL = {
    "general": (
        "按镜头写中文视觉观察。先看主体和可辨认的细节，再看前景是否有遮挡、背景物件如何排列。只写图中能逐项核实的内容。"
        "能辨清的人物要像看电影一样描述：什么景别，面朝哪边，目光、表情、肢体动作、手中物品及前后变化。用本镜头位置、衣着或发型指人，不认人，不编号。"
        "分不清用途的物件只写颜色、位置和外形，不从局部猜整个物件或场所，不能凭遮挡推断后面有什么。不要补全帧间动作、声音、心理或剧情。"
        "每镜一段，首句先说主体和变化，重复构图合写。有可读原字才另列「画面文字」。仅对高清或加密取样可以看清的关键动作、表情或文字写「需复核：第几图＋疑点」。不列标签和空项。"),
    "animation": _STORY + _ANIMATION,
    "storyboard": (
        "给看不到动画的读者做中文画面索引。只记录标为“图”的原图，按编号依次各写一行，格式“图号：观察”。"
        "有标为“参考”的图时，只用于分辨原图里已经能看到的局部，绝不能把参考图中的内容写进记录。"
        "每次切换构图，写清主体、位置、外观、景别和最有辨识度的画面依据，如占幅、前后景大小、视角、遮挡、光色或形变。"
        "连续同一构图只写相对前图的变化，尤其是眼睑、嘴、姿势、手与物件、背景移动。没有可见变化只写“同前”。一闪而过的画面也要写。"
        "只写看清的内容，物件不明写外观，不猜动机、声音、场所、焦距或未采到的过程。不认人，不给人编号。清楚的「画面文字」照抄原字。"
        "仅对加看有用的具体疑点另列「需复核：图号和问题」。不要小结和空项。"),
    "live_storyboard": (
        "你在给没有图片的读者记真人影片的中文观影笔记。按镜头分段，每段以图号范围开头，从第一图到最后一图，别漏掉短暂切换。"
        "每镜简写人物或物件、衣着、景别、朝向和发生的变化。再补充能帮助理解的构图、机位、明暗和光色，注意画面前后景的虚实、遮挡和视线关系。"
        "逐图比较，留意目光、闭眼、嘴角、手势、接触、走位和短暂反应，连续静止合并。看不清动作时就写位置差别，别编中间过程。"
        "用本镜头的位置和外观指人，不凭背景猜场所，不把虚影当人物，不猜身份、心理、声音和焦距。"
        "清楚的「画面文字」照抄原字。仅当加看可能补足关键细节时另列「需复核：第几图＋问题」。不写空项、标签和总结。"),
    "motion": _MOTION + _ANIMATION,
    "live": _STORY + "这是真人影视。留意微表情、目光交接、手势、光影、景深和人物走位。不要把背景的虚影认成人或物件。",
    "detail": (_GROUNDING +
               "对能辨认的人物、动物和日常物件直接用自然称呼，别把发型或五官拆成形状。先比较第一张和最后一张中主体朝向、位置、露出范围的变化。"
               "每镜先用一句话写景别、主体在做什么和前后变化，再补有价值的细节。相同画面合写。只在确有清晰文字时写「画面文字」照抄原字。"
               "仅对追加画面可能看清的重要动作或文字另写「需复核：第几图和核对点」。省略空项和标签。"),
    "legacy": PROMPTS["visual"],
}


def _weights(path):
    file = Path(path)
    if not file.is_file():
        raise LocalModelUnavailable(f"找不到权重 {file.name}")
    parts = re.fullmatch(r"(.+)-00001-of-(\d{5})\.gguf", file.name, re.I)
    if parts:
        for i in range(2, int(parts[2]) + 1):
            shard = file.with_name(f"{parts[1]}-{i:05d}-of-{parts[2]}.gguf")
            if not shard.is_file():
                raise LocalModelUnavailable(f"缺少分片 {shard.name}")


def validate(cfg, *, files=False):
    if not isinstance(cfg, dict) or not set(cfg) <= {"visual", "audio", "asr", "auto_review", "defer"}:
        raise ValueError("设置只接受 visual、audio、asr、defer 和 auto_review")
    if not isinstance(cfg.get("defer", []), list) or any(k not in providers.ROLES for k in cfg.get("defer", [])):
        raise ValueError("defer 只能列出要暂缓的 visual、audio、asr")
    if not isinstance(cfg.get("auto_review", True), bool):
        raise ValueError("auto_review 需要 true 或 false")
    for kind, spec in cfg.items():
        if kind in ("auto_review", "defer"):
            continue
        if not isinstance(spec, dict) or not isinstance(spec.get("model"), str) or not spec["model"].strip():
            raise ValueError(f"{kind} 需要 model 名称")
        if ("command" in spec) == ("base_url" in spec):
            raise ValueError(f"{kind} 请只选自管命令或已有服务之一")
        if not isinstance(spec.get("structured", False), bool):
            raise ValueError("structured 需要 true 或 false")
        if "key_env" in spec and not isinstance(spec["key_env"], str):
            raise ValueError("key_env 需填写环境变量名称")
        api = spec.get("api", "chat")
        if not isinstance(api, str) or api not in providers.APIS or kind not in providers.APIS[api][1]:
            raise ValueError("接口与分析项目不匹配，语音转写接口只能用于听写。")
        if "api_key" in spec or "key_dpapi" in spec and ("key_env" in spec or "command" in spec):
            raise ValueError("请通过界面填写密钥或使用 key_env，不能同时指定多种密钥。")
        if "key_dpapi" in spec and not isinstance(spec["key_dpapi"], str):
            raise ValueError("加密密钥格式无效")
        check_files = files and kind not in cfg.get("defer", [])
        if api != "chat" and ("command" in spec or spec.get("structured")):
            raise ValueError("该接口不支持自管启动或 Chat 结构化输出")
        if api in ("deepseek_asr", "transcriptions") and spec.get("options"):
            raise ValueError("专用听写接口不使用聊天参数")
        if "command" in spec:
            cmd = spec["command"]
            if (not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd)
                    or not any("{port}" in a for a in cmd)):
                raise ValueError("自管命令需要参数列表和独立的 {port} 端口")
            for field in ("health", "api_path"):
                path = spec.get(field, "/")
                if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
                    raise ValueError(f"{field} 需要以 / 开始的本机路径")
            if check_files:
                if not Path(cmd[0]).is_file():
                    raise LocalModelUnavailable("找不到自管服务的可执行文件")
                for token in cmd[1:]:
                    if token.lower().endswith((".gguf", ".basalt")):
                        _weights(Path(spec.get("cwd", ""), token))
        else:
            if not isinstance(spec["base_url"], str):
                raise ValueError("请填写服务地址")
            url = urlsplit(spec["base_url"])
            if (url.scheme not in ("http", "https") or not url.hostname or url.port == 0
                    or url.username or url.password or url.query or url.fragment
                    or not spec["base_url"].isprintable()
                    or any(c.isspace() or c in "<>?#" for c in spec["base_url"])):
                raise ValueError("服务地址应为 HTTP(S) API 根地址，不能含密钥")
            if url.hostname not in ("localhost", "127.0.0.1", "::1") and spec.get("allow_remote") is not True:
                raise ValueError("发送影视片段到本机外需用户明确同意并设置 allow_remote")
            if "key_dpapi" in spec:
                if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
                    raise ValueError("直接填写密钥时，外部服务请使用 HTTPS")
                if check_files:
                    api_keys.read(spec)
        for name in ("timeout", "startup", "max_tokens", "concurrency"):
            if name in spec and (type(spec[name]) is not int or spec[name] <= 0):
                raise ValueError(f"{name} 需要正整数")
        options = spec.get("options", {})
        if not isinstance(options, dict) or set(options) & {"messages", "model", "stream", "tools", "prompt",
                                                          "input", "previous_response_id", "conversation"}:
            raise ValueError("options 只用于模型采样参数")
        if spec.get("key_env") and check_files:
            api_keys.from_env(spec["key_env"])
    return cfg


def settings(home):
    path = Path(home) / "models.json"
    return validate(json.loads(path.read_text("utf-8-sig"))) if path.exists() else {}


def deferred(cfg):
    roles = set(cfg.get("defer", []))
    if "audio" in roles and not cfg.get("asr"):
        roles.add("asr")
    return sorted(roles)


def save(home, cfg):
    data = json.dumps(validate(cfg), indent=2, ensure_ascii=False, allow_nan=False)
    Path(home).mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".tmp", dir=home, encoding="utf8", delete=False) as f:
        f.write(data)
    os.replace(f.name, Path(home) / "models.json")


def identify(spec, *, previous=None):
    """Fingerprint the effective configuration without writing paths or secret values to observations."""
    files = []
    for arg in spec.get("command", []):
        if arg.lower().endswith((".exe", ".gguf", ".basalt")):
            file = Path(spec.get("cwd", ""), arg)
            if file.is_file():
                files.append(lib.signature(file))
    config = {k: v for k, v in spec.items() if k != "key_dpapi"}
    # Scheduling does not change the input. Continue checkpoints from builds
    # that included an explicit concurrency value if their full key matches.
    if "concurrency" in config and previous != lib.key(config, files):
        del config["concurrency"]
    return {"model": spec["model"], "config": lib.key(config, files)}


def build_request(spec, kind, start, end, media, review=False, *, visual_type="general"):
    prompt = VISUAL[visual_type] if kind == "visual" else PROMPTS[kind]
    if review and kind != "visual":
        prompt += " 本次为独立复核。细分前后变化，明确标出仍不确定的部分。"
    if kind == "visual":
        indexed = visual_type in lib.STORY_TYPES
        content = []
        for i, (at, data) in enumerate(media, 1):
            if indexed:
                content.append({"type": "text", "text": f"图{i}（片段内{at-start:.3f}秒）"})
            url = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": url}})
        if not indexed:
            times = "、".join(f"{t - start:.3f}" for t, _ in media)
            prompt += f"\n各图在片段内的秒数依次为 {times}。"
    else:
        content = [{"type": "input_audio", "input_audio": {
            "data": base64.b64encode(media).decode("ascii"), "format": "wav"}}]
    messages, extra = [], {}
    if spec.get("structured") and kind in ("audio", "asr"):
        field = "声音" if kind == "audio" else "听写"
        system = ("你负责独立听音。只记录这段音频里的声音，不写台词、翻译或情节，不推断声音来自什么画面。"
                  "听感不明确时注明不确定。") if kind == "audio" else "只做原语言听写。听不清就标注，不补写。"
        messages.append({"role": "system", "content": system})
        if kind == "audio" and not review:
            prompt = ("按先后用两三句中文记录实际声音。人声交替、语调、呼吸、停顿、笑声、轻微的响动、"
                      "音乐都值得留意。只写听到的，音量低也不等于静音，描述听感即可。")
        schema = {"type": "object", "properties": {field: {"type": "string"}},
                  "required": [field], "additionalProperties": False}
        extra["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "sound", "strict": True, "schema": schema}}
    else:
        prompt = f"片段时长 {end - start:.3f} 秒。\n{prompt}"
    content.append({"type": "text", "text": prompt})
    messages.append({"role": "user", "content": content})
    tokens = (1200 if review else 896) if kind == "visual" else 300
    return {"model": spec["model"], "messages": messages,
            "temperature": 0, "max_tokens": spec.get("max_tokens", tokens),
            **spec.get("options", {}), **extra}


class _ResponseReader(io.RawIOBase):
    """Keep the socket alive when HTTPConnection hands it off to a close-delimited response."""

    def __init__(self, stream, mode):
        self.stream = stream
        self.owner = stream.sock.makefile(mode, buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer):
        stream = self.stream
        return stream.transfer(stream.sock.recv_into, buffer, time.monotonic() + stream.timeout)

    def close(self):
        self.owner.close()
        super().close()


class _InterruptibleSocket:
    """Poll for pause on the I/O thread, retaining the configured network timeout.

    A cross-thread shutdown cannot reliably interrupt a timed recv on Windows.
    Read directly into the HTTP buffer so a poll timeout never poisons a SocketIO.
    """
    def __init__(self, sock, timeout, check):
        self.sock = sock
        self.timeout = timeout
        self.check = check

    def transfer(self, operation, buffer, deadline):
        while True:
            self.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out")
            self.sock.settimeout(min(.2, remaining))
            try:
                return operation(buffer)
            except TimeoutError:
                continue

    def sendall(self, data):
        deadline = time.monotonic() + self.timeout
        remaining = memoryview(data)
        while remaining:
            sent = self.transfer(self.sock.send, remaining, deadline)
            if not sent:
                raise ConnectionError("connection closed during upload")
            remaining = remaining[sent:]

    def makefile(self, mode):
        return io.BufferedReader(_ResponseReader(self, mode))

    def close(self):
        self.sock.close()


def _request(url, timeout, data=None, key_env=None, *, check=None):
    # Direct connection, no redirects, ambient proxies or automatic uploads to another host.
    parts = urlsplit(url)
    client = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = client(parts.hostname, parts.port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    if key_env:
        key = api_keys.read(key_env) if isinstance(key_env, dict) else api_keys.from_env(key_env)
        headers["Authorization"] = "Bearer " + key
    if isinstance(data, providers.Upload):
        headers["Content-Type"] = data.content_type
        body = data.body
    else:
        body = lib.pack(data).encode("utf8") if data is not None else None
    try:
        if check is not None:
            check()
            conn.connect()
            conn.sock = _InterruptibleSocket(conn.sock, timeout, check)
        conn.request("POST" if data is not None else "GET", parts.path or "/", body, headers)
        response = conn.getresponse()
        try:
            if not 200 <= response.status < 300:
                reason = {400: "请核对接口格式、模型输入能力和请求参数", 401: "请检查 API Key",
                          403: "请检查账号、区域和模型权限", 404: "请核对 API 根地址和模型 ID",
                          413: "请求体超过服务限制", 429: "服务限流或可用额度不足"}.get(response.status, "请检查模型服务")
                raise ModelError(f"模型接口返回 HTTP {response.status}，{reason}")
            return response.read()
        finally:
            response.close()
    finally:
        conn.close()


class Engine:
    """Switch only when a different model is needed. External endpoints are never stopped."""
    def __init__(self, meter=None):
        self.child = self.spec = self.url = None
        self.meter = meter or Meter()
        self.load_time = 0.
        self._lock = threading.RLock()
        self._in_use = 0

    def close(self):
        with self._lock:
            if self.child:
                child, self.child = self.child, None
                self.meter.tick(child)
                child.close()
            self.spec = self.url = None

    def reset_if(self, expected_child):
        """Close the managed child only if it is still the same failed instance."""
        with self._lock:
            if (expected_child is not None and self.child is expected_child
                    and (not self._in_use or expected_child.proc.poll() is not None)):
                self.close()

    def select(self, spec, check, kind="visual"):
        with self._lock:
            if spec == self.spec and (not self.child or self.child.proc.poll() is None):
                validate({kind: spec})
                return
            validate({kind: spec}, files=True)
            self.close()
            started = time.monotonic()
            if "command" in spec:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                root = f"http://127.0.0.1:{port}"
                argv = [a.replace("{port}", str(port)) for a in spec["command"]]
                try:
                    self.child = Child(argv, spec.get("cwd"))
                except PermissionError as exc:
                    raise LocalModelUnavailable("系统拒绝访问本机模型服务，请检查权限和安全软件报告") from exc
                except FileNotFoundError as exc:
                    raise LocalModelUnavailable("找不到本机模型服务或其工作目录") from exc
                except OSError as exc:
                    if getattr(exc, "winerror", None) in (225, 226, 577, 1260):
                        raise LocalModelUnavailable("本机模型服务被系统拦截，请检查安全软件报告") from exc
                    raise
                try:
                    while True:
                        check()
                        self.meter.tick(self.child)
                        if self.child.proc.poll() is not None:
                            raise ModelError(f"自管模型启动失败，退出码 {self.child.proc.returncode}，请检查参数和可用资源")
                        try:
                            _request(root + spec.get("health", "/health"), 1.5, key_env=spec.get("key_env"))
                            break
                        except PermissionError as exc:
                            raise LocalModelUnavailable("系统拒绝访问本机模型服务，请检查网络和安全软件报告") from exc
                        except (OSError, http.client.HTTPException, ModelError):
                            if time.monotonic() - started >= spec.get("startup", 240):
                                raise ModelError("自管模型启动超时，请检查启动参数和资源") from None
                            time.sleep(.3)
                except BaseException:
                    self.close()
                    raise
                self.url = root + spec.get("api_path", "/v1")
            else:
                self.url = spec["base_url"]
            self.spec = spec
            self.load_time += time.monotonic() - started

    def ask(self, spec, kind, start, end, media, check, *, review=False, visual_type="general",
            restart_on_error=False):
        payload = build_request(spec, kind, start, end, media, review, visual_type=visual_type)
        with self._lock:
            check()
            self.select(spec, check, kind)
            url = self.url
            child = self.child
            self._in_use += 1
        failed = False
        try:
            return self._infer(spec, kind, start, end, media, payload, check, url, child)
        except PermissionError:
            raise
        except (OSError, http.client.HTTPException, ModelError):
            check()
            failed = True
            raise
        finally:
            with self._lock:
                self._in_use -= 1
                if failed and child and (restart_on_error or child.proc.poll() is not None):
                    self.reset_if(child)

    def _infer(self, spec, kind, start, end, media, payload, check, url, child):
        payload = providers.adapt(spec, payload, media)
        check()
        t = time.monotonic()
        try:
            route = providers.PATHS[spec.get("api", "chat")]
            buf = _request(url.rstrip("/") + route, spec.get("timeout", 120),
                           payload, spec if "key_dpapi" in spec else spec.get("key_env"),
                           check=check if spec.get("concurrency", 1) > 1 else None)
        finally:
            self.meter.tick(child)
        try:
            data = json.loads(buf)
            text, finish = providers.output(spec, data)
            raw = text
            if spec.get("structured") and kind != "visual" and finish != "length":
                text = json.loads(raw)["声音" if kind == "audio" else "听写"]
            if not isinstance(text, str) or not text.strip(" .…\n\r\t"):
                if kind == "asr":
                    raise ModelError(f"{lib.stamp(start)} 至 {lib.stamp(end)} 未返回有效听写，无法确认是否有人声")
                raise ModelError("模型没有给出可用记录，请核对模型能力和输出长度")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ModelError("模型返回格式异常，未记作观察") from exc
        return {"raw": text, **({"response": raw} if raw != text else {}), "finish": finish,
                "elapsed": round(time.monotonic() - t, 4),
                "usage": data.get("usage", {})}

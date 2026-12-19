"""Explicit OpenAI-compatible endpoints or one process owned by this worker."""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import library as lib
from .runtime import Child, Meter

PROMPTS = {
    "visual": (
        "你在为影视资料库记录按时间排列的独立取样帧。只记录图片直接支持的内容。"
        "分镜头简练记录前后变化，写清构图、外观、位置、视线、短暂表情、动作、物件和环境。静止或重复帧合写。"
        "只描述确实看见的姿态与接触关系。不能把前一帧的物品带入后一帧，切勿补全帧间过程。"
        "每次提到人都用本画面的外观或位置，例如「左侧白衣人」。严禁用字母、数字或代号称呼人物。"
        "不要命名、认定跨镜头身份，不猜动机、对白、因果和声音。"
        "分行写「画面」「画面文字」「标签」。画面文字按原文抄录，看不清标明，不编字。"
        "标签用具体可检索的名词和动作。仅在重新细看能核对重要文字或动作时，另写「需复核」和具体疑点。"),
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


def _weights(path):
    file = Path(path)
    if not file.is_file():
        raise ValueError(f"找不到权重 {file.name}")
    parts = re.fullmatch(r"(.+)-00001-of-(\d{5})\.gguf", file.name, re.I)
    if parts:
        for i in range(2, int(parts[2]) + 1):
            shard = file.with_name(f"{parts[1]}-{i:05d}-of-{parts[2]}.gguf")
            if not shard.is_file():
                raise ValueError(f"缺少分片 {shard.name}")


def validate(cfg, *, files=False):
    if not isinstance(cfg, dict) or not set(cfg) <= {"visual", "audio", "asr", "auto_review"}:
        raise ValueError("设置只接受 visual、audio、asr 和 auto_review")
    if not isinstance(cfg.get("auto_review", True), bool):
        raise ValueError("auto_review 需要 true 或 false")
    for kind, spec in cfg.items():
        if kind == "auto_review":
            continue
        if not isinstance(spec, dict) or not isinstance(spec.get("model"), str) or not spec["model"].strip():
            raise ValueError(f"{kind} 需要 model 名称")
        if ("command" in spec) == ("base_url" in spec):
            raise ValueError(f"{kind} 请只选自管命令或已有服务之一")
        if not isinstance(spec.get("structured", False), bool):
            raise ValueError("structured 需要 true 或 false")
        if "key_env" in spec and not isinstance(spec["key_env"], str):
            raise ValueError("key_env 需填写环境变量名称")
        if "command" in spec:
            cmd = spec["command"]
            if (not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd)
                    or not any("{port}" in a for a in cmd)):
                raise ValueError("自管命令需要参数列表和独立的 {port} 端口")
            for field in ("health", "api_path"):
                path = spec.get(field, "/")
                if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
                    raise ValueError(f"{field} 需要以 / 开始的本机路径")
            if files:
                if not Path(cmd[0]).is_file():
                    raise ValueError("找不到自管服务的可执行文件")
                for token in cmd[1:]:
                    if token.lower().endswith(".gguf"):
                        _weights(Path(spec.get("cwd", ""), token))
        else:
            if not isinstance(spec["base_url"], str):
                raise ValueError("请填写服务地址")
            url = urlsplit(spec["base_url"])
            if (url.scheme not in ("http", "https") or not url.hostname or url.port == 0
                    or url.username or url.password or url.query or url.fragment):
                raise ValueError("服务地址应为 HTTP(S) API 根地址，不能含密钥")
            if url.hostname not in ("localhost", "127.0.0.1", "::1") and spec.get("allow_remote") is not True:
                raise ValueError("发送影视片段到本机外需用户明确同意并设置 allow_remote")
        for name in ("timeout", "startup", "max_tokens"):
            if name in spec and (type(spec[name]) is not int or spec[name] <= 0):
                raise ValueError(f"{name} 需要正整数")
        options = spec.get("options", {})
        if not isinstance(options, dict) or set(options) & {"messages", "model", "stream", "tools", "prompt"}:
            raise ValueError("options 只用于模型采样参数")
        if spec.get("key_env") and files and not os.environ.get(spec["key_env"]):
            raise ValueError("服务要求的环境变量未设置")
    return cfg


def settings(home):
    path = Path(home) / "models.json"
    return validate(json.loads(path.read_text("utf-8-sig"))) if path.exists() else {}


def save(home, cfg):
    data = json.dumps(validate(cfg), indent=2, ensure_ascii=False, allow_nan=False)
    Path(home).mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".tmp", dir=home, encoding="utf8", delete=False) as f:
        f.write(data)
    os.replace(f.name, Path(home) / "models.json")


def identify(spec):
    """Fingerprint the effective configuration without writing paths or secret values to observations."""
    files = []
    for arg in spec.get("command", []):
        if arg.lower().endswith((".exe", ".gguf")):
            file = Path(spec.get("cwd", ""), arg)
            if file.is_file():
                files.append(lib.signature(file))
    return {"model": spec["model"], "config": lib.key(spec, files)}


def build_request(spec, kind, start, end, media, review=False):
    prompt = PROMPTS[kind]
    if review:
        prompt += " 本次为独立复核。细分前后变化，明确标出仍不确定的部分。"
        if kind == "visual":
            prompt += " 逐镜均使用外观和位置指称人。画面文字逐段抄录，重复行只写一次。"
    if kind == "visual":
        content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," +
                    base64.b64encode(data).decode("ascii")}} for _, data in media]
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


def _request(url, timeout, data=None, key_env=None):
    # Direct connection, no redirects, ambient proxies or automatic uploads to another host.
    parts = urlsplit(url)
    client = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = client(parts.hostname, parts.port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    if key_env:
        headers["Authorization"] = "Bearer " + os.environ[key_env]
    try:
        conn.request("POST" if data is not None else "GET", parts.path or "/",
                     lib.pack(data).encode("utf8") if data is not None else None, headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise ModelError(f"模型接口返回 HTTP {response.status}，请检查服务、模型能力和上下文长度")
        return response.read()
    finally:
        conn.close()


class Engine:
    """Switch only when a different model is needed. External endpoints are never stopped."""
    def __init__(self, meter=None):
        self.child = self.spec = self.url = None
        self.meter = meter or Meter()
        self.load_time = 0.

    def close(self):
        if self.child:
            child, self.child = self.child, None
            self.meter.tick(child)
            child.close()
        self.spec = self.url = None

    def select(self, spec, check):
        if spec == self.spec and (not self.child or self.child.proc.poll() is None):
            return
        self.close()
        validate({"visual": spec}, files=True)
        started = time.monotonic()
        if "command" in spec:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            root = f"http://127.0.0.1:{port}"
            argv = [a.replace("{port}", str(port)) for a in spec["command"]]
            self.child = Child(argv, spec.get("cwd"))
            try:
                while True:
                    check()
                    self.meter.tick(self.child)
                    if self.child.proc.poll() is not None:
                        raise ModelError(f"自管模型启动失败，退出码 {self.child.proc.returncode}，请检查参数和可用资源")
                    try:
                        _request(root + spec.get("health", "/health"), 1.5, key_env=spec.get("key_env"))
                        break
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

    def ask(self, spec, kind, start, end, media, check, *, review=False):
        payload = build_request(spec, kind, start, end, media, review)
        self.select(spec, check)
        check()
        t = time.monotonic()
        try:
            buf = _request(self.url.rstrip("/") + "/chat/completions", spec.get("timeout", 120),
                           payload, spec.get("key_env"))
            data = json.loads(buf)
            choice = data["choices"][0]
            text = choice["message"]["content"]
            raw = text
            if spec.get("structured") and kind != "visual" and choice.get("finish_reason") != "length":
                text = json.loads(raw)["声音" if kind == "audio" else "听写"]
            if not isinstance(text, str) or not text.strip(" .…\n\r\t"):
                raise ModelError("模型没有给出可用记录，请核对模型能力和输出长度")
        except (json.JSONDecodeError, KeyError, IndexError, TypeError, UnicodeError) as exc:
            raise ModelError("模型返回格式异常，未记作观察") from exc
        finally:
            self.meter.tick(self.child)
        return {"raw": text, **({"response": raw} if raw != text else {}), "finish": choice.get("finish_reason"),
                "elapsed": round(time.monotonic() - t, 4),
                "usage": data.get("usage", {})}

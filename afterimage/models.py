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

from . import api_keys, audio_prompts, prompt_files, prompts, providers, visual_prompts
from . import library as lib
from .runtime import Child, Meter

# Keep the public prompt dictionaries available to existing local agents.
PROMPTS = prompts.PROMPTS
VISUAL = prompts.VISUAL
PACKS = {"visual": visual_prompts, "audio": audio_prompts}


class ModelError(RuntimeError):
    pass


class LocalModelUnavailable(ValueError):
    """A shared local dependency cannot be opened. Retrying every clip cannot fix it."""


def service_spec(spec):
    """Share a service with other tasks without inheriting their instructions."""
    keys = ("prompt_files", "_visual_pack", "_audio_pack")
    if not any(key in spec for key in keys):
        return spec
    return {k: v for k, v in spec.items() if k not in keys}


def mount(spec, kind="visual"):
    """Resolve only the active model. Workers reuse this snapshot across all requests in a job."""
    if kind == "asr":
        return service_spec(spec)
    if "prompt_files" not in spec:
        return spec
    prompt_files.check_paths(spec["prompt_files"])
    bound = service_spec(spec)
    if path := prompt_files.selected(spec):
        try:
            pack = PACKS[kind].load(path)
            if spec.get("prompt_style") == "concise" and not pack.concise:
                raise ValueError(f"请在{lib.LABELS[kind]}提示词文件中提供 concise，或取消精简风格")
        except ValueError as exc:
            raise LocalModelUnavailable(f"{Path(path).name} · {exc}") from None
        bound[f"_{kind}_pack"] = pack
    return bound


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
        if "prompt_style" in spec and spec["prompt_style"] not in ("standard", "concise"):
            raise ValueError("prompt_style 可选 standard 或 concise")
        if "image_layout" in spec and (kind != "visual" or spec["image_layout"] not in ("auto", "images_first")):
            raise ValueError("image_layout 只用于画面，可选 auto 或 images_first")
        for role, module in PACKS.items():
            key = f"_{role}_pack"
            if key in spec and (role != kind or not isinstance(spec[key], module.Pack)):
                raise ValueError(f"请在 {role}.prompt_files 配置{lib.LABELS[role]}提示词文件")
        if "prompt_files" in spec:
            if kind not in PACKS:
                raise ValueError("prompt_files 只用于画面和声音，听写使用独立指令")
            prompt_files.check_paths(spec["prompt_files"])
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
        if check_files and kind in PACKS:
            mount(spec, kind)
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


def identify(spec, *, kind="visual", previous=None, visual_type=None, review=False):
    """Fingerprint the effective configuration without writing paths or secret values to observations."""
    spec = mount(spec, kind)
    files = []
    for arg in spec.get("command", []):
        if arg.lower().endswith((".exe", ".gguf", ".basalt")):
            file = Path(spec.get("cwd", ""), arg)
            if file.is_file():
                files.append(lib.signature(file))
    config = {k: v for k, v in service_spec(spec).items() if k != "key_dpapi"}
    # Scheduling does not change the input. Continue checkpoints from builds
    # that included an explicit concurrency value if their full key matches.
    if "concurrency" in config and previous != lib.key(config, files):
        del config["concurrency"]
    identity = {"model": spec["model"], "config": lib.key(config, files)}
    if pack := spec.get("_visual_pack"):
        identity["visual_instructions"] = pack.fingerprint(visual_type, review=review, style=spec.get("prompt_style"))
    if pack := spec.get("_audio_pack"):
        identity["audio_instructions"] = lib.key(pack.recipe(review=review, style=spec.get("prompt_style")))
    return identity


def build_request(spec, kind, start, end, media, review=False, *, visual_type="general", visual_focus=None):
    spec = mount(spec, kind)
    structured = spec.get("structured") and kind in ("audio", "asr")
    system, template, indexed = None, None, visual_type in lib.STORY_TYPES
    if kind == "visual" and (pack := spec.get("_visual_pack")):
        template, indexed = pack.recipe(visual_type, review=review, focus=visual_focus, style=spec.get("prompt_style"))
    elif kind == "audio" and (pack := spec.get("_audio_pack")):
        system, template = pack.recipe(review=review, style=spec.get("prompt_style"))
    system, prompt = prompts.instructions(kind, visual_type, end - start, review=review,
                                          style=spec.get("prompt_style"), structured=structured,
                                          system=system, template=template,
                                          count=len(media) if template and kind == "visual" else 0)
    if kind == "visual":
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
    if system:
        messages.append({"role": "system", "content": system})
    if structured:
        field = "声音" if kind == "audio" else "听写"
        schema = {"type": "object", "properties": {field: {"type": "string"}},
                  "required": [field], "additionalProperties": False}
        extra["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "sound", "strict": True, "schema": schema}}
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
        self._state = threading.Condition()
        self._in_use = 0
        self._restart_pending = False

    def close(self):
        with self._state:
            self._in_use = 0
            self._restart_pending = False
            self._state.notify_all()
            if self.child:
                child, self.child = self.child, None
                self.meter.tick(child)
                child.close()
            self.spec = self.url = None

    def reset_if(self, expected_child):
        """Close the managed child only if it is still the same failed instance."""
        with self._state:
            if expected_child is None or self.child is not expected_child:
                return
            if self._in_use and expected_child.proc.poll() is None:
                # Stop sending new work until another reply proves the server
                # is healthy or the remaining requests have all failed.
                self._restart_pending = True
            else:
                self.close()

    def select(self, spec, check, kind="visual"):
        # Editing a pack between jobs never requires reloading the model.
        spec = service_spec(mount(spec, kind))
        with self._state:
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
            visual_focus=None, restart_on_error=False):
        spec = mount(spec, kind)
        payload = build_request(spec, kind, start, end, media, review, visual_type=visual_type, visual_focus=visual_focus)
        with self._state:
            while self._restart_pending:
                check()
                if self.child.proc.poll() is not None:
                    self.close()
                    break
                self._state.wait(.15)
            check()
            self.select(spec, check, kind)
            url = self.url
            child = self.child
            if child:
                self._in_use += 1
        succeeded = restart = False
        try:
            result = self._infer(spec, kind, start, end, media, payload, check, url, child)
            succeeded = True
            return result
        except PermissionError:
            raise
        except (OSError, http.client.HTTPException, ModelError):
            restart = restart_on_error
            check()
            raise
        finally:
            with self._state:
                if child and self.child is child:
                    self._in_use -= 1
                    # Cancellation cannot vouch for a child already awaiting a
                    # restart. Only an actual answer can clear that decision.
                    if succeeded and self._restart_pending:
                        self._restart_pending = False
                        self._state.notify_all()
                    elif not succeeded and (restart or self._restart_pending or child.proc.poll() is not None):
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
            text, finish = providers.output(spec, data, kind=kind)
            raw = text
            if spec.get("structured") and kind != "visual" and not providers.truncated(finish):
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

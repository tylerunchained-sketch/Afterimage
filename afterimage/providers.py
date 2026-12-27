"""Provider presets and wire formats. All transports use the existing direct HTTP client."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

ROLES = ("visual", "audio", "asr")
APIS = {
    "chat": ("Chat Completions", ROLES),
    "responses": ("Responses", ROLES),
    "frames": ("千问 · 视频帧序列", ("visual",)),
    "transcriptions": ("Audio Transcriptions", ("asr",)),
    "deepseek_asr": ("DeepSeek ASR", ("asr",)),
}
PATHS = {"chat": "/chat/completions", "frames": "/chat/completions", "responses": "/responses",
         "transcriptions": "/audio/transcriptions", "deepseek_asr": "/tools/asr"}


@dataclass(frozen=True)
class Preset:
    name: str
    root: str
    env: str
    # Role -> (protocol, editable initial model)
    models: dict

    def spec(self, role):
        api, model = self.models[role]
        spec = {"base_url": self.root, "key_env": self.env, "model": model, "api": api, "allow_remote": True}
        if self.env == "DEEPSEEK_API_KEY" and api == "chat":
            spec["options"] = {"thinking": {"type": "disabled"}}
        if api == "frames":
            spec["options"] = {"enable_thinking": False}
        return spec


PRESETS = (
    Preset("OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY",
           {"visual": ("responses", "gpt-5.4-mini"), "audio": ("chat", "gpt-audio-1.5"),
            "asr": ("transcriptions", "gpt-transcribe")}),
    Preset("DeepSeek", "https://api.deepseek.com", "DEEPSEEK_API_KEY",
           {"visual": ("chat", "deepseek-flash")}),
    Preset("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY",
           {"asr": ("deepseek_asr", "asr")}),
    Preset("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY",
           {role: ("chat", "gemini-helium") for role in ROLES}),
    Preset("千问 · 国际", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY",
           {"visual": ("frames", "qwen3.6-flash")}),
    Preset("千问 · 北京", "https://dashscope.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY",
           {"visual": ("frames", "qwen3.6-flash")}),
    Preset("Groq · Whisper", "https://api.groq.com/openai/v1", "GROQ_API_KEY",
           {"asr": ("transcriptions", "whisper-large-v3-turbo")}),
)


@dataclass
class Upload:
    body: bytes
    content_type: str


def transcription(model, wav):
    boundary = uuid.uuid4().hex
    fields = ""
    if model is not None:
        fields = f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{model}\r\n'
    fields += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="clip.wav"\r\n'
               "Content-Type: audio/wav\r\n\r\n")
    return Upload(fields.encode() + wav + f"\r\n--{boundary}--\r\n".encode(),
                  "multipart/form-data; boundary=" + boundary)


def adapt(spec, payload, media):
    api = spec.get("api", "chat")
    if api in ("transcriptions", "deepseek_asr"):
        return transcription(spec["model"] if api == "transcriptions" else None, media)
    parts = payload["messages"][-1]["content"]
    if api == "frames" and len(media) >= 4:
        # Preserve sampling order and irregular timestamps. Never pad short clips.
        frames = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
        prompt = "\n".join(part["text"] for part in parts if part["type"] == "text")
        parts[:] = [{"type": "video", "video": frames},
                    {"type": "text", "text": "按所给顺序对应各帧，间隔可能不等。\n" + prompt}]
    elif spec.get("image_layout") == "images_first" and len(parts) > 1 and parts[0]["type"] == "text":
        # Some servers accept only a contiguous group of images. Keep the storyboard
        # prompt and every original frame label, including the irregular timestamps.
        labels = "\n".join(p["text"] for p in parts if p["type"] == "text")
        parts[:] = [p for p in parts if p["type"] == "image_url"] + [{"type": "text", "text": labels}]
    if api != "responses":
        return payload
    content = []
    for part in parts:
        if part["type"] == "image_url":
            content.append({"type": "input_image", "image_url": part["image_url"]["url"]})
        elif part["type"] == "input_audio":
            content.append({"type": "input_audio", "audio_url": "data:audio/wav;base64," +
                            part["input_audio"]["data"]})
        else:
            content.append({"type": "input_text", "text": part["text"]})
    result = {"model": spec["model"], "input": [{"role": "user", "content": content}],
              "store": False, **spec.get("options", {})}
    if payload["messages"][0]["role"] == "system":
        result["input"].insert(0, payload["messages"][0])
    if "max_tokens" in spec:
        result["max_output_tokens"] = spec["max_tokens"]
    return result


def truncated(reason):
    return isinstance(reason, str) and reason.lower() in ("length", "max_tokens", "max_output_tokens")


def _chat_text(message, structured):
    if message.get("refusal") or message.get("role", "assistant") != "assistant":
        raise ValueError("没有返回助手回答")
    content = message["content"]
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise TypeError("模型没有返回文本")
    parts = []
    for part in content:
        kind = part["type"]
        if kind in ("reasoning", "thinking"):
            continue
        if kind not in ("text", "output_text") or not isinstance(part["text"], str):
            raise ValueError("无法读取助手回答")
        parts.append(part["text"])
    return ("" if structured else "\n").join(parts)


def output(spec, data, *, kind=None):
    api = spec.get("api", "chat")
    if api in ("transcriptions", "deepseek_asr"):
        if data.get("error") or not isinstance(data.get("text"), str):
            raise ValueError("转写失败")
        text = data["text"]
        return (text if any(c not in ".…" and not c.isspace() for c in text) else "[未转写出文字]"), "stop"
    if api == "responses":
        status = data["status"]
        if status == "incomplete" and (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens":
            finish = "length"
        elif status == "completed":
            finish = "stop"
        else:
            raise ValueError("响应未完成")
        text = "\n".join(part["text"] for msg in data["output"] if msg["type"] == "message"
                         and msg["role"] == "assistant" for part in msg["content"] if part["type"] == "output_text")
        return text, finish
    choice = data["choices"][0]
    if choice.get("finish_reason") in ("content_filter", "tool_calls", "function_call"):
        raise ValueError("没有返回可用文本")
    structured = spec.get("structured") and kind != "visual"
    return _chat_text(choice["message"], structured), choice.get("finish_reason")

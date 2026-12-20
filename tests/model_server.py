"""A test-only HTTP fixture that rejects mixed modalities and simulates failures."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import re
import sys
import time

port, log = int(sys.argv[1]), Path(sys.argv[2])
options = set(sys.argv[3:])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send({"status": "ok"})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        content = payload["messages"][0]["content"]
        kinds = [p["type"] for p in content[:-1]]
        prompt = content[-1]["text"]
        if "text" in kinds:
            tags = content[:-1:2]
            if kinds != ["text", "image_url"] * len(tags) or not all(
                    re.fullmatch(rf"图{i}（片段内\d+\.\d{{3}}秒）", tag["text"]) for i, tag in enumerate(tags, 1)):
                self.send_error(400)
                return
            kinds = kinds[1::2]
        if len(payload["messages"]) != 1 or len(set(kinds)) != 1 or "外面下雨" in prompt:
            self.send_error(400)
            return
        kind = "visual" if kinds[0] == "image_url" else "asr" if "逐字听写" in prompt else "audio"
        with log.open("a", encoding="utf8") as f:
            f.write(json.dumps([os.getpid(), kind, "本次为独立复核" in prompt, len(kinds)]) + "\n")
        if "slow" in options:
            time.sleep(.32)
        if "fail" in options and kind == "visual":
            self.send_error(503)
            return
        text = {"visual": "画面：白色闪光\n标签：灯、闪光", "audio": "有持续的音调。", "asr": "[无人声]"}[kind]
        if "unsure" in options and kind == "visual":
            text += "\n需复核：小字看不清"
        self.send({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


HTTPServer(("127.0.0.1", port), Handler).serve_forever()

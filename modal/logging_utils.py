# ログ・SSE 配信ユーティリティ: 構造化ログ出力と経過秒数付きストリーミング転送
import base64
import contextlib
import json
import queue
import sys
import threading
import time
import traceback


def log(event: str, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


class LogForwarder:
    def __init__(self, original, emit):
        self.original = original
        self.emit = emit
        self.pending = ""

    def write(self, text):
        written = self.original.write(text)
        self.pending += text
        while "\n" in self.pending or "\r" in self.pending:
            positions = [
                pos
                for pos in (self.pending.find("\n"), self.pending.find("\r"))
                if pos >= 0
            ]
            index = min(positions)
            line, self.pending = self.pending[:index], self.pending[index + 1 :]
            if line.strip():
                self.emit(line)
        if len(self.pending) > 4096:
            self.emit(self.pending[:4096])
            self.pending = self.pending[4096:]
        return written

    def flush(self):
        self.original.flush()

    def finish(self):
        if self.pending.strip():
            self.emit(self.pending)
        self.pending = ""
        self.flush()

    def __getattr__(self, name):
        return getattr(self.original, name)


def format_log_line(message: str) -> str:
    try:
        payload = json.loads(message)
    except Exception:
        return message
    if not isinstance(payload, dict) or "event" not in payload:
        return message
    event = payload["event"]
    details = ", ".join(f"{k}={v}" for k, v in payload.items() if k != "event")
    return f"{event} ({details})" if details else str(event)


def conversion_events(convert, mime: str = "video/mp4"):
    events = queue.Queue()
    started = time.perf_counter()

    def emit(message):
        elapsed = time.perf_counter() - started
        events.put(
            {"type": "log", "message": f"[{elapsed:6.2f}s] {format_log_line(message)}"}
        )

    def run():
        stdout = LogForwarder(sys.stdout, emit)
        stderr = LogForwarder(sys.stderr, emit)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                try:
                    data = convert()
                finally:
                    stdout.finish()
                    stderr.finish()
            events.put(
                {
                    "type": "result",
                    "mime": mime,
                    "data": base64.b64encode(data).decode("ascii"),
                }
            )
        except Exception:
            traceback.print_exc()
            events.put({"type": "error", "message": "音声の変換に失敗しました。"})
        finally:
            events.put(None)

    threading.Thread(target=run, daemon=True).start()
    while True:
        event = events.get()
        if event is None:
            break
        yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"

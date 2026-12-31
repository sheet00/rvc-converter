# TTS 処理: AivisSpeech Engine (localhost:10101) でテキストから WAV を生成
import json
import subprocess
import time
import urllib.parse
import urllib.request

ENGINE_URL = "http://127.0.0.1:10101"
DEFAULT_SPEAKER = 1878365376
_engine_proc = None


import shutil
from pathlib import Path


def _find_engine_cmd() -> list[str]:
    run_py = Path("/opt/aivisspeech-engine/run.py")
    for py in (
        "/opt/aivisspeech-engine/.venv/bin/python",
        "/opt/aivisspeech-engine/venv/bin/python",
        "/opt/conda/bin/python",
        "/usr/bin/python3",
    ):
        if Path(py).is_file():
            return [py, str(run_py), "--host", "127.0.0.1", "--port", "10101"]
    return ["python3", str(run_py), "--host", "127.0.0.1", "--port", "10101"]


def _ensure_engine():
    global _engine_proc
    if _engine_proc is not None and _engine_proc.poll() is None:
        return
    try:
        urllib.request.urlopen(f"{ENGINE_URL}/version", timeout=1)
        return
    except Exception:
        pass

    _engine_proc = subprocess.Popen(
        _find_engine_cmd(),
    )
    for _ in range(120):
        try:
            urllib.request.urlopen(f"{ENGINE_URL}/version", timeout=1)
            return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("AivisSpeech Engine failed to start")


def get_speakers() -> list[dict]:
    _ensure_engine()
    with urllib.request.urlopen(f"{ENGINE_URL}/speakers", timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def synthesize(text: str, speaker: int = DEFAULT_SPEAKER) -> bytes:
    _ensure_engine()
    sid = speaker if speaker >= 100 else DEFAULT_SPEAKER

    q_url = f"{ENGINE_URL}/audio_query?text={urllib.parse.quote(text)}&speaker={sid}"
    req = urllib.request.Request(q_url, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        query_json = resp.read()

    s_url = f"{ENGINE_URL}/synthesis?speaker={sid}"
    req = urllib.request.Request(
        s_url,
        data=query_json,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()

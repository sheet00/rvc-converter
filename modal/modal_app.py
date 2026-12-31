import base64
import cProfile
import contextlib
import io
import json
import os
import pstats
import queue
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path

import modal

APP_NAME = "rvc-converter"
VOLUME_NAME = "rvc-models"
MODELS_DIR = Path("/models")
DEFAULT_MODEL = "hanazawa_v4"
APPLIO_DIR = "/applio"
GPU_TYPES = [
    value.strip()
    for value in os.environ.get("RVC_GPU_TYPES", "A100-40GB,L40S,A10,L4,T4").split(",")
    if value.strip()
]
if not GPU_TYPES:
    raise ValueError("RVC_GPU_TYPES must contain at least one GPU type")
try:
    SCALEDOWN_WINDOW = int(os.environ.get("RVC_SCALEDOWN_WINDOW", "60"))
except ValueError as exc:
    raise ValueError("RVC_SCALEDOWN_WINDOW must be a non-negative integer") from exc
if SCALEDOWN_WINDOW < 0:
    raise ValueError("RVC_SCALEDOWN_WINDOW must be a non-negative integer")


def _log(event: str, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


class _LogForwarder:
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


def _format_log_line(message: str) -> str:
    try:
        payload = json.loads(message)
    except Exception:
        return message
    if not isinstance(payload, dict) or "event" not in payload:
        return message
    event = payload["event"]
    details = ", ".join(f"{k}={v}" for k, v in payload.items() if k != "event")
    return f"{event} ({details})" if details else str(event)


def _conversion_events(convert):
    events = queue.Queue()
    started = time.perf_counter()

    def emit(message):
        elapsed = time.perf_counter() - started
        events.put(
            {"type": "log", "message": f"[{elapsed:6.2f}s] {_format_log_line(message)}"}
        )

    def run():
        stdout = _LogForwarder(sys.stdout, emit)
        stderr = _LogForwarder(sys.stderr, emit)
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
                    "mime": "video/mp4",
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


image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "libsndfile1", "git")
    .run_commands(
        f"git clone --depth 1 https://github.com/IAHispano/Applio.git {APPLIO_DIR}",
        # 依存関係のインストール前にWeb UIと学習専用のパッケージを除く。
        f"cd {APPLIO_DIR} && sed -i -E '/^(gradio|tensorboard|matplotlib|pynvml)/Id' requirements.txt",
        f"cd {APPLIO_DIR} && pip install --no-cache-dir -r requirements.txt",
    )
    # CPUイメージのビルド時にNumbaをコンパイルし、GPUコンテナで再利用する。
    # 汎用コードを生成することで異なるCPUホストに対応する。
    .env({"NUMBA_CPU_NAME": "generic", "NUMBA_CACHE_DIR": "/opt/numba-cache"})
    .run_commands(
        # 推論に必要なファイルを事前にダウンロードする。
        f"cd {APPLIO_DIR} && python core.py prerequisites --models --no-exe || python core.py prerequisites --models",
        # ヘッドレス推論に必要なものだけを残す。
        f"rm -rf {APPLIO_DIR}/tabs {APPLIO_DIR}/app.py {APPLIO_DIR}/.git",
        "python -c 'import librosa.core.audio; import librosa.util.utils'",
    )
    .pip_install(
        "fastapi[standard]",
        "python-multipart",
    )
)

volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=False)
app = modal.App(APP_NAME)


def _find_model_files(model_name: str) -> tuple[Path, Path | None]:
    model_dir = MODELS_DIR / model_name
    if not model_dir.is_dir():
        raise FileNotFoundError(f"Model not found: {model_name}")

    pth_files = sorted(model_dir.glob("*.pth"))
    if not pth_files:
        raise FileNotFoundError(f"No .pth file in {model_name}")

    index_files = sorted(model_dir.glob("*.index"))
    return pth_files[0], index_files[0] if index_files else None


@app.cls(
    gpu=GPU_TYPES,
    image=image,
    volumes={str(MODELS_DIR): volume},
    secrets=[modal.Secret.from_name("rvc-api-key")],
    scaledown_window=SCALEDOWN_WINDOW,
    max_containers=1,
)
class RVCConverter:
    @modal.enter()
    def setup(self):
        started = time.perf_counter()
        _log("setup_start")
        self.gpu = None
        try:
            gpu = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
            self.gpu = gpu
            _log("gpu_detected", gpu=gpu)
        except (OSError, subprocess.SubprocessError):
            _log("gpu_detection_failed")
        os.chdir(APPLIO_DIR)
        if APPLIO_DIR not in sys.path:
            sys.path.insert(0, APPLIO_DIR)
        try:
            import core

            self.run_infer_script = core.run_infer_script
        except Exception:
            _log(
                "setup_failed", elapsed_ms=round((time.perf_counter() - started) * 1000)
            )
            raise
        _log("setup_complete", elapsed_ms=round((time.perf_counter() - started) * 1000))

    @modal.asgi_app()
    def web(self):
        from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
        from fastapi.responses import Response, StreamingResponse

        api = FastAPI(title="rvc-converter")

        @api.post("/convert")
        async def convert(
            file: UploadFile = File(...),
            model: str = Form(DEFAULT_MODEL),
            f0up_key: int = Form(0),
            f0method: str = Form("rmvpe"),
            index_rate: float = Form(0.75),
            volume_envelope: float = Form(1.0),
            protect: float = Form(0.5),
            authorization: str | None = Header(default=None),
            accept: str | None = Header(default=None),
        ):
            started = time.perf_counter()
            request_id = uuid.uuid4().hex[:12]
            expected_key = os.environ.get("MODAL_API_KEY", "")
            if not expected_key or authorization != f"Bearer {expected_key}":
                raise HTTPException(status_code=401, detail="Unauthorized")

            _log("request_start", request_id=request_id, model=model, f0method=f0method)
            stage = time.perf_counter()
            try:
                pth_path, index_path = _find_model_files(model)
            except FileNotFoundError as e:
                _log(
                    "model_lookup_failed",
                    request_id=request_id,
                    elapsed_ms=round((time.perf_counter() - stage) * 1000),
                )
                raise HTTPException(status_code=404, detail=str(e))
            _log(
                "model_lookup_complete",
                request_id=request_id,
                elapsed_ms=round((time.perf_counter() - stage) * 1000),
            )

            stage = time.perf_counter()
            suffix = Path(file.filename or "input.wav").suffix or ".wav"
            audio_bytes = await file.read()
            if not audio_bytes:
                _log("audio_empty", request_id=request_id)
                raise HTTPException(status_code=400, detail="Empty audio file")
            _log(
                "audio_read_complete",
                request_id=request_id,
                elapsed_ms=round((time.perf_counter() - stage) * 1000),
                bytes=len(audio_bytes),
            )

            def convert_audio():
                with tempfile.TemporaryDirectory() as tmpdir:
                    in_path = Path(tmpdir) / f"input{suffix}"
                    out_path = Path(tmpdir) / "output.wav"
                    in_path.write_bytes(audio_bytes)

                    stage = time.perf_counter()
                    if self.gpu:
                        _log("gpu_detected", gpu=self.gpu)
                    _log("inference_start", request_id=request_id)
                    profiler = (
                        cProfile.Profile()
                        if os.environ.get("RVC_PROFILE_INFERENCE") == "1"
                        else None
                    )
                    try:
                        if profiler:
                            profiler.enable()
                        self.run_infer_script(
                            pitch=f0up_key,
                            index_rate=index_rate,
                            volume_envelope=volume_envelope,
                            protect=protect,
                            f0_method=f0method,
                            input_path=str(in_path),
                            output_path=str(out_path),
                            pth_path=str(pth_path),
                            index_path=str(index_path) if index_path else "",
                            f0_autotune=False,
                            f0_autotune_strength=1.0,
                            proposed_pitch=False,
                            proposed_pitch_threshold=155.0,
                            export_format="WAV",
                            embedder_model="contentvec",
                        )
                    except Exception:
                        _log(
                            "inference_failed",
                            request_id=request_id,
                            elapsed_ms=round((time.perf_counter() - stage) * 1000),
                        )
                        raise
                    finally:
                        if profiler:
                            profiler.disable()
                            report = io.StringIO()
                            pstats.Stats(
                                profiler, stream=report
                            ).strip_dirs().sort_stats("cumulative").print_stats(20)
                            _log(
                                "inference_profile",
                                request_id=request_id,
                                profile=report.getvalue(),
                            )
                    _log(
                        "inference_complete",
                        request_id=request_id,
                        elapsed_ms=round((time.perf_counter() - stage) * 1000),
                    )

                    stage = time.perf_counter()
                    mp4_path = Path(tmpdir) / "output.mp4"
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-nostdin",
                            "-v",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            "color=c=black:s=640x360:r=30",
                            "-i",
                            str(out_path),
                            "-c:v",
                            "libx264",
                            "-pix_fmt",
                            "yuv420p",
                            "-c:a",
                            "aac",
                            "-b:a",
                            "192k",
                            "-shortest",
                            "-movflags",
                            "+faststart",
                            str(mp4_path),
                        ],
                        check=True,
                        capture_output=True,
                    )
                    result_bytes = mp4_path.read_bytes()
                    _log(
                        "output_read_complete",
                        request_id=request_id,
                        elapsed_ms=round((time.perf_counter() - stage) * 1000),
                        bytes=len(result_bytes),
                    )

                _log(
                    "request_complete",
                    request_id=request_id,
                    elapsed_ms=round((time.perf_counter() - started) * 1000),
                )
                return result_bytes

            if accept and "text/event-stream" in accept.lower():
                return StreamingResponse(
                    _conversion_events(convert_audio),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
                )

            result_bytes = convert_audio()
            return Response(
                content=result_bytes,
                media_type="video/mp4",
                headers={"Content-Disposition": 'attachment; filename="converted.mp4"'},
            )

        return api

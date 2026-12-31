# 共通入口: FastAPI ゲートウェイ（/convert は GPU の RVC、/tts は CPU の VOICEVOX へ振り分け）
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import modal

from logging_utils import conversion_events, log as _log
from qwen_voice import clone_speech
from rvc import MODELS_DIR, find_model_files, infer_and_mux
from tts import get_speakers, synthesize

APP_NAME = "rvc-converter"
VOLUME_NAME = "rvc-models"
APPLIO_DIR = "/opt/applio"
ALLOWED_F0_METHODS = {"rmvpe", "fcpe", "crepe", "crepe-tiny"}
ALLOWED_SUFFIXES = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm"}
GPU_TYPES = [
    gpu.strip()
    for gpu in os.environ.get("RVC_GPU_TYPES", "A100-40GB,T4").split(",")
    if gpu.strip()
]
if not GPU_TYPES:
    raise ValueError("RVC_GPU_TYPES must specify at least one GPU type")
try:
    SCALEDOWN_WINDOW = int(os.environ.get("RVC_SCALEDOWN_WINDOW", "60"))
except ValueError as exc:
    raise ValueError("RVC_SCALEDOWN_WINDOW must be a non-negative integer") from exc
if SCALEDOWN_WINDOW < 0:
    raise ValueError("RVC_SCALEDOWN_WINDOW must be a non-negative integer")

_HERE = Path(__file__).parent

api_image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install("fastapi[standard]", "python-multipart")
    .add_local_file(_HERE / "logging_utils.py", "/root/logging_utils.py")
    .add_local_file(_HERE / "qwen_voice.py", "/root/qwen_voice.py")
    .add_local_file(_HERE / "rvc.py", "/root/rvc.py")
    .add_local_file(_HERE / "tts.py", "/root/tts.py")
)

rvc_image = (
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
    .add_local_file(_HERE / "logging_utils.py", "/root/logging_utils.py")
    .add_local_file(_HERE / "qwen_voice.py", "/root/qwen_voice.py")
    .add_local_file(_HERE / "rvc.py", "/root/rvc.py")
    .add_local_file(_HERE / "tts.py", "/root/tts.py")
)

tts_image = (
    modal.Image.from_registry(
        "ghcr.io/aivis-project/aivisspeech-engine:nvidia-latest",
        add_python="3.11",
    )
    .add_local_file(_HERE / "logging_utils.py", "/root/logging_utils.py")
    .add_local_file(_HERE / "qwen_voice.py", "/root/qwen_voice.py")
    .add_local_file(_HERE / "rvc.py", "/root/rvc.py")
    .add_local_file(_HERE / "tts.py", "/root/tts.py")
)

volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=False)
aivis_volume = modal.Volume.from_name("aivis-models", create_if_missing=True)
hf_volume = modal.Volume.from_name("hf-cache", create_if_missing=True)
app = modal.App(APP_NAME)

qwen_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "libsndfile1", "git", "sox")
    .pip_install("torch", "torchaudio", "soundfile", "qwen-tts")
    .env({"HF_HOME": "/root/.cache/huggingface", "TRITON_DEFAULT_FP_FUSION": "1"})
    .add_local_file(_HERE / "logging_utils.py", "/root/logging_utils.py")
    .add_local_file(_HERE / "qwen_voice.py", "/root/qwen_voice.py")
    .add_local_file(_HERE / "rvc.py", "/root/rvc.py")
    .add_local_file(_HERE / "tts.py", "/root/tts.py")
)


@app.function(
    image=qwen_image,
    gpu=GPU_TYPES,
    scaledown_window=60,
    max_containers=1,
    timeout=300,
    volumes={"/root/.cache/huggingface": hf_volume},
    is_generator=True,
)
def qwen_tts_clone_stream(
    text: str,
    ref_audio_bytes: bytes,
    ref_suffix: str = ".wav",
    ref_text: str = "",
    language: str = "Japanese",
):
    def run():
        _log("qwen_tts_start", chars=len(text), has_ref_text=bool(ref_text.strip()), language=language)
        started = time.perf_counter()
        with tempfile.TemporaryDirectory() as tmpdir:
            ref_path = Path(tmpdir) / f"ref{ref_suffix}"
            ref_path.write_bytes(ref_audio_bytes)
            wav_bytes = clone_speech(
                text=text,
                ref_audio_path=ref_path,
                ref_text=ref_text,
                language=language,
            )
        hf_volume.commit()
        _log("qwen_tts_complete", elapsed_ms=round((time.perf_counter() - started) * 1000), bytes=len(wav_bytes))
        return wav_bytes

    yield from conversion_events(run, mime="audio/wav")


@app.function(
    image=qwen_image,
    gpu=GPU_TYPES,
    scaledown_window=60,
    max_containers=1,
    timeout=300,
    volumes={"/root/.cache/huggingface": hf_volume},
)
def qwen_tts_clone(
    text: str,
    ref_audio_bytes: bytes,
    ref_suffix: str = ".wav",
    ref_text: str = "",
    language: str = "Japanese",
) -> bytes:
    with tempfile.TemporaryDirectory() as tmpdir:
        ref_path = Path(tmpdir) / f"ref{ref_suffix}"
        ref_path.write_bytes(ref_audio_bytes)
        wav_bytes = clone_speech(
            text=text,
            ref_audio_path=ref_path,
            ref_text=ref_text,
            language=language,
        )
    hf_volume.commit()
    return wav_bytes


@app.function(
    image=tts_image,
    gpu=GPU_TYPES,
    scaledown_window=60,
    max_containers=1,
    timeout=180,
    volumes={"/root/.local/share/AivisSpeech-Engine-Dev": aivis_volume},
)
def tts_speakers() -> list[dict]:
    return get_speakers()


@app.function(
    image=tts_image,
    gpu=GPU_TYPES,
    scaledown_window=60,
    max_containers=1,
    timeout=180,
    volumes={"/root/.local/share/AivisSpeech-Engine-Dev": aivis_volume},
)
def tts_synthesize(text: str, speaker: int = 0) -> bytes:
    wav_bytes = synthesize(text, speaker)
    aivis_volume.commit()
    return wav_bytes


@app.cls(
    image=rvc_image,
    gpu=GPU_TYPES,
    scaledown_window=SCALEDOWN_WINDOW,
    max_containers=1,
    timeout=300,
    volumes={str(MODELS_DIR): volume},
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
        import core

        self.run_infer_script = core.run_infer_script
        _log("setup_complete", elapsed_ms=round((time.perf_counter() - started) * 1000))

    @modal.method(is_generator=True)
    def convert_stream(
        self,
        audio_bytes: bytes,
        suffix: str,
        model: str,
        f0up_key: int,
        f0method: str,
        index_rate: float,
        volume_envelope: float,
        protect: float,
        request_id: str,
    ):
        def run():
            started = time.perf_counter()
            pth_path, index_path = find_model_files(model)
            with tempfile.TemporaryDirectory() as tmpdir:
                in_path = Path(tmpdir) / f"input{suffix}"
                in_path.write_bytes(audio_bytes)
                if self.gpu:
                    _log("gpu_detected", gpu=self.gpu)
                return infer_and_mux(
                    run_infer_script=self.run_infer_script,
                    tmpdir=tmpdir,
                    in_path=in_path,
                    request_id=request_id,
                    started=started,
                    pth_path=pth_path,
                    index_path=index_path,
                    f0up_key=f0up_key,
                    f0method=f0method,
                    index_rate=index_rate,
                    volume_envelope=volume_envelope,
                    protect=protect,
                )

        yield from conversion_events(run)

    @modal.method()
    def convert(
        self,
        audio_bytes: bytes,
        suffix: str,
        model: str,
        f0up_key: int,
        f0method: str,
        index_rate: float,
        volume_envelope: float,
        protect: float,
        request_id: str,
    ) -> bytes:
        started = time.perf_counter()
        pth_path, index_path = find_model_files(model)
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / f"input{suffix}"
            in_path.write_bytes(audio_bytes)
            if self.gpu:
                _log("gpu_detected", gpu=self.gpu)
            return infer_and_mux(
                run_infer_script=self.run_infer_script,
                tmpdir=tmpdir,
                in_path=in_path,
                request_id=request_id,
                started=started,
                pth_path=pth_path,
                index_path=index_path,
                f0up_key=f0up_key,
                f0method=f0method,
                index_rate=index_rate,
                volume_envelope=volume_envelope,
                protect=protect,
            )


@app.function(
    image=api_image,
    scaledown_window=60,
    timeout=300,
    secrets=[modal.Secret.from_name("rvc-api-key")],
)
@modal.asgi_app()
def web():
    from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
    from fastapi.responses import Response, StreamingResponse

    api = FastAPI(title="rvc-converter")
    converter = RVCConverter()

    def _authorize(authorization: str | None):
        if authorization != f"Bearer {os.environ['MODAL_API_KEY']}":
            raise HTTPException(status_code=401, detail="Unauthorized")

    @api.post("/convert")
    async def convert(
        file: UploadFile = File(...),
        model: str = Form("hanazawa_v4"),
        f0up_key: int = Form(0),
        f0method: str = Form("rmvpe"),
        index_rate: float = Form(0.75),
        volume_envelope: float = Form(1.0),
        protect: float = Form(0.5),
        authorization: str | None = Header(default=None),
        accept: str | None = Header(default=None),
    ):
        _authorize(authorization)
        if f0method not in ALLOWED_F0_METHODS:
            raise HTTPException(status_code=400, detail=f"Invalid f0method: {f0method}")

        request_id = uuid.uuid4().hex[:12]
        suffix = Path(file.filename or "input.wav").suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            suffix = ".wav"
        audio_bytes = await file.read()

        def run():
            return converter.convert.remote(
                audio_bytes=audio_bytes,
                suffix=suffix,
                model=model,
                f0up_key=f0up_key,
                f0method=f0method,
                index_rate=index_rate,
                volume_envelope=volume_envelope,
                protect=protect,
                request_id=request_id,
            )

        if accept and "text/event-stream" in accept.lower():
            return StreamingResponse(
                converter.convert_stream.remote_gen(
                    audio_bytes=audio_bytes,
                    suffix=suffix,
                    model=model,
                    f0up_key=f0up_key,
                    f0method=f0method,
                    index_rate=index_rate,
                    volume_envelope=volume_envelope,
                    protect=protect,
                    request_id=request_id,
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
            )
        return Response(
            content=run(),
            media_type="video/mp4",
            headers={"Content-Disposition": 'attachment; filename="converted.mp4"'},
        )

    @api.get("/speakers")
    async def speakers(authorization: str | None = Header(default=None)):
        _authorize(authorization)
        return await tts_speakers.remote.aio()

    @api.post("/qwen-tts")
    async def qwen_tts(
        text: str = Form(...),
        ref_audio: UploadFile = File(...),
        ref_text: str = Form(""),
        language: str = Form("Japanese"),
        authorization: str | None = Header(default=None),
        accept: str | None = Header(default=None),
    ):
        _authorize(authorization)
        text = text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Text is required")
        if len(text) > 500:
            raise HTTPException(status_code=400, detail="Text too long (max 500 chars)")

        suffix = Path(ref_audio.filename or "ref.wav").suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            suffix = ".wav"
        ref_bytes = await ref_audio.read()
        if not ref_bytes:
            raise HTTPException(status_code=400, detail="ref_audio is required")

        if accept and "text/event-stream" in accept.lower():
            return StreamingResponse(
                qwen_tts_clone_stream.remote_gen(
                    text=text,
                    ref_audio_bytes=ref_bytes,
                    ref_suffix=suffix,
                    ref_text=ref_text,
                    language=language,
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
            )

        wav_bytes = await qwen_tts_clone.remote.aio(
            text=text,
            ref_audio_bytes=ref_bytes,
            ref_suffix=suffix,
            ref_text=ref_text,
            language=language,
        )
        return Response(
            content=wav_bytes,
            media_type="audio/wav",
            headers={"Content-Disposition": 'attachment; filename="qwen_tts.wav"'},
        )

    @api.post("/tts")
    async def tts(
        text: str = Form(...),
        speaker: int = Form(0),
        authorization: str | None = Header(default=None),
    ):
        _authorize(authorization)
        text = text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Text is required")
        if len(text) > 500:
            raise HTTPException(status_code=400, detail="Text too long (max 500 chars)")

        wav_bytes = await tts_synthesize.remote.aio(text, speaker)
        return Response(
            content=wav_bytes,
            media_type="audio/wav",
            headers={"Content-Disposition": 'attachment; filename="tts.wav"'},
        )

    return api

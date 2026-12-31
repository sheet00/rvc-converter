# RVC 推論処理: モデル探索・Applio 推論・ffmpeg での MP4 変換
import cProfile
import io
import os
import pstats
import subprocess
import time
from pathlib import Path

from logging_utils import log as _log

MODELS_DIR = Path("/models")


def find_model_files(model_name: str) -> tuple[str, str]:
    from fastapi import HTTPException

    model_dir = MODELS_DIR / model_name
    if not model_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"Model not found: {model_name}")
    pths = sorted(model_dir.glob("*.pth"))
    if not pths:
        raise HTTPException(
            status_code=404, detail=f"No .pth file in model: {model_name}"
        )
    indexes = sorted(model_dir.glob("*.index"))
    return str(pths[0]), str(indexes[0]) if indexes else ""


def infer_and_mux(
    *,
    run_infer_script,
    tmpdir: str,
    in_path: Path,
    request_id: str,
    started: float,
    pth_path: str,
    index_path: str,
    f0up_key: int,
    f0method: str,
    index_rate: float,
    volume_envelope: float,
    protect: float,
) -> bytes:
    out_path = Path(tmpdir) / "output.wav"
    mp4_path = Path(tmpdir) / "output.mp4"

    stage = time.perf_counter()
    _log("inference_start", request_id=request_id)
    profiler = (
        cProfile.Profile()
        if os.environ.get("RVC_PROFILE_INFERENCE") == "1"
        else None
    )
    try:
        if profiler:
            profiler.enable()
        run_infer_script(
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
            pstats.Stats(profiler, stream=report).strip_dirs().sort_stats(
                "cumulative"
            ).print_stats(20)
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
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30",
            "-i", str(out_path),
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", "-movflags", "+faststart", str(mp4_path),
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

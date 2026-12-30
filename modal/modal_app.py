import os
import sys
import tempfile
from pathlib import Path

import modal

APP_NAME = "rvc-converter"
VOLUME_NAME = "rvc-models"
MODELS_DIR = Path("/models")
DEFAULT_MODEL = "hanazawa_v4"
APPLIO_DIR = "/applio"

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "libsndfile1", "git")
    .run_commands(
        f"git clone --depth 1 https://github.com/IAHispano/Applio.git {APPLIO_DIR}",
        # Remove Web UI / training-only packages before installing requirements
        f"cd {APPLIO_DIR} && sed -i -E '/^(gradio|tensorboard|matplotlib|pynvml)/Id' requirements.txt",
        f"cd {APPLIO_DIR} && pip install --no-cache-dir -r requirements.txt",
    )
    .run_commands(
        # Pre-download inference prerequisites (Click boolean flags)
        f"cd {APPLIO_DIR} && python core.py prerequisites --models --no-exe || python core.py prerequisites --models",
        # Keep only what we need for headless inference
        f"rm -rf {APPLIO_DIR}/tabs {APPLIO_DIR}/app.py {APPLIO_DIR}/.git",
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
    gpu="T4",
    image=image,
    volumes={str(MODELS_DIR): volume},
    secrets=[modal.Secret.from_name("rvc-api-key")],
    scaledown_window=2,
    max_containers=1,
)
class RVCConverter:
    @modal.enter()
    def setup(self):
        os.chdir(APPLIO_DIR)
        if APPLIO_DIR not in sys.path:
            sys.path.insert(0, APPLIO_DIR)
        import core

        self.run_infer_script = core.run_infer_script

    @modal.asgi_app()
    def web(self):
        from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
        from fastapi.responses import Response

        api = FastAPI(title="rvc-converter")

        @api.post("/convert")
        async def convert(
            file: UploadFile = File(...),
            model: str = Form(DEFAULT_MODEL),
            f0up_key: int = Form(0),
            f0method: str = Form("rmvpe"),
            index_rate: float = Form(0.75),
            volume_envelope: float = Form(1.0),
            protect: float = Form(0.33),
            authorization: str | None = Header(default=None),
        ):
            expected_key = os.environ.get("MODAL_API_KEY", "")
            if not expected_key or authorization != f"Bearer {expected_key}":
                raise HTTPException(status_code=401, detail="Unauthorized")

            try:
                pth_path, index_path = _find_model_files(model)
            except FileNotFoundError as e:
                raise HTTPException(status_code=404, detail=str(e))

            suffix = Path(file.filename or "input.wav").suffix or ".wav"
            audio_bytes = await file.read()
            if not audio_bytes:
                raise HTTPException(status_code=400, detail="Empty audio file")

            with tempfile.TemporaryDirectory() as tmpdir:
                in_path = Path(tmpdir) / f"input{suffix}"
                out_path = Path(tmpdir) / "output.wav"
                in_path.write_bytes(audio_bytes)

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

                result_bytes = out_path.read_bytes()

            return Response(
                content=result_bytes,
                media_type="audio/wav",
                headers={"Content-Disposition": 'attachment; filename="converted.wav"'},
            )

        return api

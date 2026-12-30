import os
import tempfile
from pathlib import Path

import modal

APP_NAME = "rvc-converter"
VOLUME_NAME = "rvc-models"
MODELS_DIR = Path("/models")
DEFAULT_MODEL = "hanazawa_v4"

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "libsndfile1")
    .run_commands("pip install 'pip<24.1'")
    .pip_install(
        "rvc-python",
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
    def load_model(self):
        from rvc_python.infer import RVCInference

        self.rvc = RVCInference(device="cuda:0")
        self.current_model = None
        self._ensure_model(DEFAULT_MODEL)

    def _ensure_model(self, model_name: str):
        if self.current_model == model_name:
            return
        pth_path, index_path = _find_model_files(model_name)
        if index_path:
            self.rvc.load_model(str(pth_path), str(index_path))
        else:
            self.rvc.load_model(str(pth_path))
        self.current_model = model_name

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
            authorization: str | None = Header(default=None),
        ):
            expected_key = os.environ.get("MODAL_API_KEY", "")
            if not expected_key or authorization != f"Bearer {expected_key}":
                raise HTTPException(status_code=401, detail="Unauthorized")

            try:
                self._ensure_model(model)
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

                self.rvc.set_params(
                    f0up_key=f0up_key,
                    f0method=f0method,
                    index_rate=index_rate,
                )
                self.rvc.infer_file(str(in_path), str(out_path))

                result_bytes = out_path.read_bytes()

            return Response(
                content=result_bytes,
                media_type="audio/wav",
                headers={"Content-Disposition": 'attachment; filename="converted.wav"'},
            )

        return api

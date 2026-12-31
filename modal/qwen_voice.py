# Qwen3-TTS 処理: ゼロショット音声クローン（GPU + Hugging Face Volume キャッシュ）
import io
from pathlib import Path

MODEL_ID = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
_model = None


def _get_model():
    global _model
    if _model is not None:
        return _model

    import torch
    from qwen_tts import Qwen3TTSModel

    _model = Qwen3TTSModel.from_pretrained(
        MODEL_ID,
        device_map="auto",
        dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
    )
    return _model


def clone_speech(
    *,
    text: str,
    ref_audio_path: Path,
    ref_text: str = "",
    language: str = "Japanese",
) -> bytes:
    import soundfile as sf

    model = _get_model()
    kwargs = {
        "text": text,
        "language": language,
        "ref_audio": str(ref_audio_path),
        "temperature": 0.3,
        "top_p": 0.8,
    }
    if ref_text.strip():
        kwargs["ref_text"] = ref_text.strip()
    else:
        kwargs["x_vector_only_mode"] = True

    wavs, sr = model.generate_voice_clone(**kwargs)
    buf = io.BytesIO()
    sf.write(buf, wavs[0], sr, format="WAV")
    return buf.getvalue()

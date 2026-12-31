function base64ToBlob(base64, mime) {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new Blob([bytes], { type: mime });
}

async function readSseOrBlob(response, onLog, fallbackMime) {
  const contentType = response.headers.get("Content-Type") || "";
  if (!contentType.toLowerCase().includes("text/event-stream") || !response.body) {
    return response.blob();
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let resultBlob = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let separatorIndex;
    while ((separatorIndex = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, separatorIndex);
      buffer = buffer.slice(separatorIndex + 2);
      for (const line of block.split("\n")) {
        if (!line.startsWith("data:")) continue;
        const raw = line.slice(5).trim();
        if (!raw) continue;
        const event = JSON.parse(raw);
        if (event.type === "log" && event.message) {
          onLog?.(event.message);
        } else if (event.type === "error") {
          throw new Error(event.message || "音声の生成に失敗しました。");
        } else if (event.type === "result" && event.data) {
          resultBlob = base64ToBlob(event.data, event.mime || fallbackMime);
        }
      }
    }
  }

  if (!resultBlob) {
    throw new Error("結果を受け取れませんでした。");
  }
  return resultBlob;
}

export async function cloneSpeechWithQwen({ text, refAudio, refText = "", language = "Japanese", onLog }) {
  const form = new FormData();
  form.append("text", text);
  form.append("ref_audio", refAudio);
  form.append("ref_text", refText);
  form.append("language", language);
  const response = await fetch(`${import.meta.env.VITE_API_URL || ""}/api/qwen-tts`, {
    method: "POST",
    headers: { Accept: "text/event-stream" },
    body: form,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `Qwen3-TTS の生成に失敗しました（${response.status}）`);
  }
  const blob = await readSseOrBlob(response, onLog, "audio/wav");
  return new File([blob], "qwen_tts.wav", { type: "audio/wav" });
}

export async function synthesizeSpeech(text, speaker = 0) {
  const form = new FormData();
  form.append("text", text);
  form.append("speaker", String(speaker));
  const response = await fetch(`${import.meta.env.VITE_API_URL || ""}/api/tts`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `音声の生成に失敗しました（${response.status}）`);
  }
  const blob = await response.blob();
  const mime = response.headers.get("Content-Type") || "audio/mpeg";
  const ext = mime.includes("wav") ? "wav" : "mp3";
  return new File([blob], `tts.${ext}`, { type: mime });
}

export async function convertAudio(file, settings, { onLog } = {}) {
  const form = new FormData();
  form.append("file", file);
  for (const [key, value] of Object.entries(settings)) form.append(key, value);
  const response = await fetch(`${import.meta.env.VITE_API_URL || ""}/api/convert`, {
    method: "POST",
    headers: { Accept: "text/event-stream" },
    body: form,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `変換に失敗しました（${response.status}）`);
  }

  const contentType = response.headers.get("Content-Type") || "";
  if (!contentType.toLowerCase().includes("text/event-stream") || !response.body) {
    return response.blob();
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let resultBlob = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let separatorIndex;
    while ((separatorIndex = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, separatorIndex);
      buffer = buffer.slice(separatorIndex + 2);
      for (const line of block.split("\n")) {
        if (!line.startsWith("data:")) continue;
        const raw = line.slice(5).trim();
        if (!raw) continue;
        const event = JSON.parse(raw);
        if (event.type === "log" && event.message) {
          onLog?.(event.message);
        } else if (event.type === "error") {
          throw new Error(event.message || "音声の変換に失敗しました。");
        } else if (event.type === "result" && event.data) {
          resultBlob = base64ToBlob(event.data, event.mime || "video/mp4");
        }
      }
    }
  }

  if (!resultBlob) {
    throw new Error("変換結果を受け取れませんでした。");
  }
  return resultBlob;
}

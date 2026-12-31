import { NonRealTimeVAD } from "@ricky0123/vad-web";
import modelURL from "@ricky0123/vad-web/dist/silero_vad_legacy.onnx?url";
import wasmURL from "../../node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.wasm?url";
import wasmModuleURL from "../../node_modules/onnxruntime-web/dist/ort-wasm-simd-threaded.mjs?url";

export async function trimAudio(blob) {
  const context = new AudioContext();
  try {
    const audio = await context.decodeAudioData(await blob.arrayBuffer());
    const channels = Array.from({ length: audio.numberOfChannels }, (_, i) => audio.getChannelData(i));
    const mono = new Float32Array(audio.length);
    for (const channel of channels) for (let i = 0; i < audio.length; i++) mono[i] += channel[i] / channels.length;
    const vad = await NonRealTimeVAD.new({
      modelURL,
      minSpeechMs: 150,
      ortConfig: (ort) => {
        ort.env.wasm.numThreads = 1;
        ort.env.wasm.wasmPaths = { wasm: new URL(wasmURL, location.href).href, mjs: new URL(wasmModuleURL, location.href).href };
      },
    });
    let start = 0;
    let found = false;
    for await (const segment of vad.run(mono, audio.sampleRate)) {
      start = Math.max(0, Math.floor((segment.start / 1000 - 0.8) * audio.sampleRate));
      found = true;
      break;
    }
    if (!found) return { status: "no-speech" };
    if (start === 0) return { status: "no-leading-silence" };
    const length = audio.length - start;
    const bytes = new ArrayBuffer(44 + length * channels.length * 2);
    const view = new DataView(bytes);
    const write = (offset, text) => [...text].forEach((char, i) => view.setUint8(offset + i, char.charCodeAt(0)));
    write(0, "RIFF"); view.setUint32(4, bytes.byteLength - 8, true); write(8, "WAVE"); write(12, "fmt ");
    view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, channels.length, true);
    view.setUint32(24, audio.sampleRate, true); view.setUint32(28, audio.sampleRate * channels.length * 2, true);
    view.setUint16(32, channels.length * 2, true); view.setUint16(34, 16, true); write(36, "data"); view.setUint32(40, bytes.byteLength - 44, true);
    let offset = 44;
    for (let i = start; i < audio.length; i++) for (const channel of channels) {
      const sample = Math.max(-1, Math.min(1, channel[i]));
      view.setInt16(offset, sample < 0 ? sample * 32768 : sample * 32767, true); offset += 2;
    }
    return { status: "trimmed", file: new File([bytes], "recording.wav", { type: "audio/wav" }) };
  } finally {
    await context.close();
  }
}

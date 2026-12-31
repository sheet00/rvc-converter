import { useEffect, useRef, useState } from "react";
import { cloneSpeechWithQwen, convertAudio, synthesizeSpeech } from "./api.js";
import { trimAudio } from "./trimAudio.js";

const initialSettings = { model: "hanazawa_v4", f0up_key: "0", f0method: "rmvpe", index_rate: "0.8", protect: "0.5" };
const QWEN_PRESETS = {
  hana_radio: {
    label: "hana_radio",
    url: "/hana_radio_ref.wav",
    filename: "hana_radio_ref.wav",
    refText: "ひとつめは勇者パーティーに可愛い子がいたので告白してみたーでした",
  },
  nadeko: {
    label: "nadeko",
    url: "/nadeko_ref.wav",
    filename: "nadeko_ref.wav",
    refText: "お母さんには、お友だちの家でお泊り会があるっていっておく",
  },
};

function resultFilename(ext = "mp4") {
  const date = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}_${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}.${ext}`;
}

export default function App() {
  const [file, setFile] = useState(null);
  const [settings, setSettings] = useState(initialSettings);
  const [result, setResult] = useState("");
  const [filename, setFilename] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [logs, setLogs] = useState([]);
  const [inputMode, setInputMode] = useState("record");
  const [ttsText, setTtsText] = useState("");
  const [ttsSpeaker, setTtsSpeaker] = useState("1878365376");
  const [ttsBusy, setTtsBusy] = useState(false);
  const [qwenPreset, setQwenPreset] = useState("hana_radio");
  const [qwenRefFile, setQwenRefFile] = useState(null);
  const [qwenRefText, setQwenRefText] = useState("");
  const [recording, setRecording] = useState(false);
  const [starting, setStarting] = useState(false);
  const [processing, setProcessing] = useState(false);
  const [original, setOriginal] = useState(null);
  const [trimmed, setTrimmed] = useState(null);
  const [trimNotice, setTrimNotice] = useState("");
  const [preview, setPreview] = useState("");
  const recorderRef = useRef(null);
  const streamRef = useRef(null);
  const timerRef = useRef(null);
  const requestRef = useRef(0);
  const logBoxRef = useRef(null);
  useEffect(() => {
    const el = logBoxRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [logs]);
  useEffect(() => () => { if (result) URL.revokeObjectURL(result); }, [result]);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);
  useEffect(() => () => { requestRef.current++; clearTimeout(timerRef.current); streamRef.current?.getTracks().forEach((track) => track.stop()); }, []);
  const change = (event) => setSettings({ ...settings, [event.target.name]: event.target.value });

  async function startRecording() {
    setError("");
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) { setError("このブラウザでは録音を利用できません。HTTPS または localhost で開いてください。"); return; }
    setStarting(true);
    const requestId = ++requestRef.current;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (requestId !== requestRef.current) { stream.getTracks().forEach((track) => track.stop()); return; }
      streamRef.current = stream;
      const recorder = new MediaRecorder(stream);
      recorderRef.current = recorder;
      const chunks = [];
      recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
      recorder.onstop = async () => {
        clearTimeout(timerRef.current);
        stream.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
        setRecording(false);
        setProcessing(true);
        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
        if (!blob.size) { setProcessing(false); setError("録音できませんでした。もう一度お試しください。"); return; }
        const extension = blob.type.includes("mp4") ? "m4a" : blob.type.includes("ogg") ? "ogg" : "webm";
        const recorded = new File([blob], `recording.${extension}`, { type: blob.type });
        setOriginal(recorded);
        setFile(recorded);
        setPreview(URL.createObjectURL(recorded));
        try {
          const output = await trimAudio(blob);
          if (output.status === "trimmed") {
            setTrimmed(output.file);
            setFile(output.file);
            setPreview(URL.createObjectURL(output.file));
            setTrimNotice("先頭の無音を取り除きました。");
          } else if (output.status === "no-speech") {
            setTrimNotice("声を検出できなかったため、元の録音を使用します。");
          } else {
            setTrimNotice("声の直前に余白を残すため、元の録音を使用します。");
          }
        } catch {
          setTrimNotice("音声を解析できなかったため、元の録音を使用します。");
        }
        setProcessing(false);
      };
      recorder.start();
      setFile(null); setOriginal(null); setTrimmed(null); setTrimNotice(""); setPreview(""); setResult(""); setRecording(true); setStarting(false);
      timerRef.current = setTimeout(() => { if (recorder.state === "recording") recorder.stop(); }, 30000);
    } catch {
      if (requestId !== requestRef.current) return;
      streamRef.current?.getTracks().forEach((track) => track.stop());
      streamRef.current = null; setStarting(false);
      setError("マイクを使用できません。ブラウザのマイク許可を確認してください。");
    }
  }

  async function generateTts() {
    const text = ttsText.trim();
    if (!text) return;
    setTtsBusy(true); setError(""); setTrimNotice(""); setTrimmed(null); setOriginal(null);
    try {
      const generated = await synthesizeSpeech(text, Number(ttsSpeaker));
      setFile(generated);
      setPreview(URL.createObjectURL(generated));
    } catch (err) {
      setError(err.message || "音声の生成に失敗しました。");
    } finally {
      setTtsBusy(false);
    }
  }

  async function generateQwen() {
    const text = ttsText.trim();
    if (!text) return;
    setTtsBusy(true); setError(""); setResult(""); setLogs([]); setTrimNotice(""); setTrimmed(null); setOriginal(null);
    try {
      let refAudio = qwenRefFile;
      let refText = qwenRefText.trim();
      const preset = QWEN_PRESETS[qwenPreset];
      if (preset) {
        const res = await fetch(preset.url);
        if (!res.ok) throw new Error("デフォルトの見本音声を読み込めませんでした。");
        const blob = await res.blob();
        refAudio = new File([blob], preset.filename, { type: "audio/wav" });
        refText = preset.refText;
      } else if (!refAudio) {
        throw new Error("見本音声をアップロードしてください。");
      }
      const generated = await cloneSpeechWithQwen({
        text,
        refAudio,
        refText,
        onLog: (message) => setLogs((prev) => [...prev, message]),
      });
      setFile(generated);
      setFilename(resultFilename("wav"));
      setResult(URL.createObjectURL(generated));
      setPreview(URL.createObjectURL(generated));
    } catch (err) {
      setError(err.message || "Qwen3-TTS の生成に失敗しました。");
    } finally {
      setTtsBusy(false);
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) { setError("ファイルは 10 MB 以下にしてください。"); return; }
    setBusy(true); setError(""); setResult(""); setLogs([]);
    try {
      const audio = await convertAudio(file, settings, {
        onLog: (message) => setLogs((prev) => [...prev, message]),
      });
      setFilename(resultFilename());
      setResult(URL.createObjectURL(audio));
    }
    catch (err) { setError(err.message || "通信に失敗しました。"); }
    finally { setBusy(false); }
  }

  return (
    <div className="app-shell">
      <header className="topbar"><div className="container page-width d-flex align-items-center justify-content-between"><a className="brand" href="/"><span className="brand-icon">✳</span> RVC <span>CONVERTER</span></a></div></header>
      <main className="container page-width">
        <form onSubmit={submit} className="converter-form">
          <section className="panel upload-panel"><div className="section-heading"><div><div className="step">STEP 01</div><h2>{inputMode === "record" ? "音声を録音" : inputMode === "tts" ? "AivisSpeech" : "Qwen3-TTS"}</h2></div><div className="mode-tabs" role="tablist"><button type="button" role="tab" aria-selected={inputMode === "record"} className={inputMode === "record" ? "is-active" : ""} onClick={() => setInputMode("record")}>録音</button><button type="button" role="tab" aria-selected={inputMode === "tts"} className={inputMode === "tts" ? "is-active" : ""} onClick={() => setInputMode("tts")}>Aivis</button><button type="button" role="tab" aria-selected={inputMode === "qwen"} className={inputMode === "qwen" ? "is-active" : ""} onClick={() => setInputMode("qwen")}>Qwen</button></div></div>{inputMode === "record" ? <div className="record-area"><button type="button" className={`record-button ${recording ? "is-recording" : ""}`} onClick={recording ? () => recorderRef.current?.stop() : startRecording} disabled={busy || starting || processing || ttsBusy}>{recording ? "■　録音を停止" : starting ? "マイクを準備中…" : processing ? "音声を処理中…" : "●　録音を開始"}</button><p aria-live="polite">{recording ? "録音中（最大30秒）" : "録音後、先頭の無音を検出できた場合に取り除きます（最大30秒）"}</p>{trimNotice && <p role="status">{trimNotice}</p>}{trimmed && <div className="mt-3"><button type="button" className="btn btn-sm download-btn" onClick={() => { const next = file === original ? trimmed : original; setFile(next); setPreview(URL.createObjectURL(next)); }}>{file === original ? "トリム後を使う" : "元の録音を使う"}</button></div>}{preview && <audio className="w-100" controls src={preview} />}</div> : inputMode === "tts" ? <div className="tts-area"><textarea className="form-control custom-input" rows={3} maxLength={500} placeholder="読み上げさせたいテキストを入力（最大500文字）" value={ttsText} onChange={(e) => setTtsText(e.target.value)} disabled={busy || ttsBusy} /><div className="d-flex gap-2 align-items-center mt-3"><select className="form-select custom-input tts-speaker" aria-label="話者" value={ttsSpeaker} onChange={(e) => setTtsSpeaker(e.target.value)} disabled={busy || ttsBusy}><optgroup label="コハク"><option value="1878365376">コハク（ノーマル）</option><option value="1878365377">コハク（あまあま）</option><option value="1878365378">コハク（せつなめ）</option><option value="1878365379">コハク（ねむたい）</option></optgroup><optgroup label="まお"><option value="888753760">まお（ノーマル）</option><option value="888753761">まお（ふつー）</option><option value="888753762">まお（あまあま）</option><option value="888753763">まお（おちつき）</option><option value="888753764">まお（からかい）</option><option value="888753765">まお（せつなめ）</option></optgroup></select><button type="button" className="record-button tts-btn" onClick={generateTts} disabled={!ttsText.trim() || busy || ttsBusy || recording}>{ttsBusy ? "生成中…" : "音声を生成"}</button></div>{preview && <audio className="w-100 mt-3" controls src={preview} />}</div> : <div className="tts-area"><label className="field-label mt-0">見本ボイス</label><div className="preset-buttons" role="radiogroup" aria-label="見本ボイス">{Object.entries(QWEN_PRESETS).map(([key, p]) => <button key={key} type="button" role="radio" aria-checked={qwenPreset === key} className={qwenPreset === key ? "is-active" : ""} onClick={() => setQwenPreset(key)} disabled={busy || ttsBusy}>{p.label}</button>)}<button type="button" role="radio" aria-checked={qwenPreset === "custom"} className={qwenPreset === "custom" ? "is-active" : ""} onClick={() => setQwenPreset("custom")} disabled={busy || ttsBusy}>自分でアップロード</button></div><label className="field-label" htmlFor="qwen-ref">見本音声（5〜10秒）</label><input id="qwen-ref" className="form-control custom-input" type="file" accept="audio/*" onChange={(e) => setQwenRefFile(e.target.files?.[0] || null)} disabled={busy || ttsBusy || qwenPreset !== "custom"} /><label className="field-label" htmlFor="qwen-ref-text">見本音声のセリフ（任意・入れると精度UP）</label><input id="qwen-ref-text" className="form-control custom-input" type="text" placeholder={qwenPreset !== "custom" ? "プリセットのデフォルトセリフを使用" : "見本音声で喋っている正確なテキスト"} value={qwenRefText} onChange={(e) => setQwenRefText(e.target.value)} disabled={busy || ttsBusy || qwenPreset !== "custom"} /><label className="field-label" htmlFor="qwen-text">読み上げさせたいテキスト</label><textarea id="qwen-text" className="form-control custom-input" rows={3} maxLength={500} placeholder="読み上げさせたいテキストを入力（最大500文字）" value={ttsText} onChange={(e) => setTtsText(e.target.value)} disabled={busy || ttsBusy} /><div className="d-flex justify-content-end mt-3"><button type="button" className="record-button tts-btn" onClick={generateQwen} disabled={!ttsText.trim() || (qwenPreset === "custom" && !qwenRefFile) || busy || ttsBusy || recording}>{ttsBusy ? "生成中…" : "音声を生成"}</button></div></div>}</section>
          {inputMode !== "qwen" && <section className="panel settings-panel"><div className="section-heading"><div><div className="step">STEP 02</div><h2>変換の設定</h2></div><span className="heading-icon">⚙</span></div><label className="field-label" htmlFor="model">モデル名</label><select id="model" className="form-select custom-input" name="model" value={settings.model} onChange={change}><option value="hanazawa_v4">hanazawa_v4</option></select><div className="range-heading"><label className="field-label" htmlFor="pitch">ピッチ調整</label><span className="value-pill">{Number(settings.f0up_key) > 0 ? "+" : ""}{settings.f0up_key}</span></div><input id="pitch" className="form-range" type="range" name="f0up_key" min="-24" max="24" value={settings.f0up_key} onChange={change} /><div className="range-labels"><span>低く</span><span>標準</span><span>高く</span></div><p className="field-help">男性から女性の声への変換は +12 が目安です。</p><div className="advanced"><div className="range-heading mt-3"><label htmlFor="index" className="field-label">インデックス比率 <span className="info" tabIndex="0" aria-label="モデルの特徴をどの程度反映するかを調整します。値を上げるとモデルの声に近づきます。">ⓘ<span className="tooltip-text" role="tooltip">モデルの特徴をどの程度反映するかを調整します。値を上げるとモデルの声に近づきます。</span></span></label><span className="value-pill">{settings.index_rate}</span></div><input id="index" className="form-range" type="range" name="index_rate" min="0" max="1" step="0.01" value={settings.index_rate} onChange={change} /><div className="range-heading mt-3"><label htmlFor="protect" className="field-label">子音の保護 <span className="info" tabIndex="0" aria-label="サ行や息づかいなどを元の録音に近づけます。値を小さくすると、これらの音をより元の声に近づけます。">ⓘ<span className="tooltip-text" role="tooltip">サ行や息づかいなどを元の録音に近づけます。値を小さくすると、これらの音をより元の声に近づけます。</span></span></label><span className="value-pill">{settings.protect}</span></div><input id="protect" className="form-range" type="range" name="protect" min="0" max="0.5" step="0.01" value={settings.protect} onChange={change} /></div>{error && <div className="alert alert-danger mt-3 mb-0" role="alert">{error}</div>}<button className="btn convert-btn w-100" type="submit" disabled={!file || busy || recording || starting || processing}>{busy ? "変換中..." : "✦　音声を変換する　→"}</button></section>}
          <section className="panel result-panel"><div className="section-heading"><div><h2>変換結果</h2></div><span className="heading-icon">♪</span></div>{result ? <><audio className="w-100 mt-3" controls autoPlay src={result} /><a className="btn download-btn mt-3" href={result} download={filename}>↓　音声をダウンロード</a></> : <div className="empty-result"><span>♫</span><p>変換した音声がここに表示されます</p></div>}{logs.length > 0 && <div className="log-box mt-3" role="log" aria-live="polite"><div className="log-title">処理ログ</div><pre ref={logBoxRef}>{logs.join("\n")}</pre></div>}</section>
        </form>
      </main>
    </div>
  );
}

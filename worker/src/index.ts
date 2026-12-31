// Worker entrypoint serving static assets and /api/convert proxy.
interface WorkerEnv extends Env {
  MODAL_ENDPOINT_URL: string;
  MODAL_API_KEY: string;
  TURNSTILE_SECRET_KEY?: string;
  ASSETS?: Fetcher;
}

const ALLOWED_F0_METHODS = new Set(["rmvpe", "fcpe", "crepe", "crepe-tiny"]);

const RATE_LIMIT_WINDOW_MS = 60_000;
const RATE_LIMIT_MAX_REQUESTS = 5;
const rateLimitMap = new Map<string, number[]>();

function isRateLimited(ip: string, now = Date.now()): boolean {
  const cutoff = now - RATE_LIMIT_WINDOW_MS;
  const recent = (rateLimitMap.get(ip) || []).filter((t) => t > cutoff);
  if (recent.length >= RATE_LIMIT_MAX_REQUESTS) {
    rateLimitMap.set(ip, recent);
    return true;
  }
  recent.push(now);
  rateLimitMap.set(ip, recent);
  return false;
}

function corsHeaders(origin: string): HeadersInit {
  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept",
    "Access-Control-Max-Age": "86400",
  };
}

function jsonError(message: string, status: number, origin: string): Response {
  return new Response(JSON.stringify({ error: message }), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...corsHeaders(origin),
    },
  });
}

function clampNumber(
  raw: FormDataEntryValue | null,
  fallback: number,
  min: number,
  max: number,
): number {
  if (typeof raw !== "string" || raw.trim() === "") return fallback;
  const n = Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

async function verifyTurnstile(
  secret: string,
  token: string,
  ip: string | null,
): Promise<boolean> {
  const body = new URLSearchParams({ secret, response: token });
  if (ip) body.set("remoteip", ip);
  const res = await fetch(
    "https://challenges.cloudflare.com/turnstile/v0/siteverify",
    {
      method: "POST",
      body,
    },
  );
  if (!res.ok) return false;
  const data = (await res.json()) as { success?: boolean };
  return data.success === true;
}

export default {
  async fetch(request: Request, env: WorkerEnv): Promise<Response> {
    const origin = env.ALLOWED_ORIGIN || "*";
    const url = new URL(request.url);

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(origin) });
    }

    if (url.pathname === "/api/health" && request.method === "GET") {
      return new Response(JSON.stringify({ ok: true }), {
        headers: {
          "Content-Type": "application/json",
          ...corsHeaders(origin),
        },
      });
    }

    if (
      (url.pathname !== "/api/convert" &&
        url.pathname !== "/api/tts" &&
        url.pathname !== "/api/qwen-tts") ||
      request.method !== "POST"
    ) {
      if (!url.pathname.startsWith("/api/") && env.ASSETS) {
        return env.ASSETS.fetch(request);
      }
      return jsonError("Not Found", 404, origin);
    }

    const requestStarted = Date.now();
    const requestOrigin = request.headers.get("Origin") || "no-origin";

    if (origin !== "*") {
      const requestOrigin = request.headers.get("Origin");
      if (!requestOrigin || (requestOrigin !== origin && requestOrigin !== url.origin)) {
        return jsonError("Forbidden", 403, origin);
      }
    }

    const clientIp = request.headers.get("CF-Connecting-IP") || "unknown";
    if (isRateLimited(clientIp)) {
      return new Response(
        JSON.stringify({ error: "リクエストが多すぎます。少し待ってから再度お試しください。" }),
        {
          status: 429,
          headers: {
            "Content-Type": "application/json",
            "Retry-After": "60",
            ...corsHeaders(origin),
          },
        },
      );
    }

    if (!env.MODAL_ENDPOINT_URL || !env.MODAL_API_KEY) {
      return jsonError("Server misconfigured", 500, origin);
    }

    if (url.pathname === "/api/tts") {
      let form: FormData;
      try {
        form = await request.formData();
      } catch {
        return jsonError("Invalid multipart/form-data request", 400, origin);
      }
      const textRaw = form.get("text");
      const text = typeof textRaw === "string" ? textRaw.trim() : "";
      if (!text) return jsonError("テキストを入力してください。", 400, origin);
      if (text.length > 500) return jsonError("テキストは500文字以内にしてください。", 400, origin);
      const speaker = Math.round(clampNumber(form.get("speaker"), 1878365376, 0, 2147483647));

      const forwardForm = new FormData();
      forwardForm.append("text", text);
      forwardForm.append("speaker", String(speaker));

      const ttsUrl = new URL("/tts", env.MODAL_ENDPOINT_URL).toString();
      console.log(`[api/tts] -> ${ttsUrl} (origin=${requestOrigin})`);
      try {
        const upstream = await fetch(ttsUrl, {
          method: "POST",
          headers: { Authorization: `Bearer ${env.MODAL_API_KEY}` },
          body: forwardForm,
        });
        console.log(`[api/tts] <- ${upstream.status} (${Date.now() - requestStarted}ms)`);
        if (!upstream.ok) {
          const detail = (await upstream.text()).slice(0, 300);
          return jsonError(
            `TTS generation failed (${upstream.status}): ${detail}`,
            upstream.status >= 500 ? 502 : upstream.status,
            origin,
          );
        }
        return new Response(upstream.body, {
          status: 200,
          headers: {
            "Content-Type": upstream.headers.get("Content-Type") || "audio/wav",
            "Cache-Control": "no-store",
            ...corsHeaders(origin),
          },
        });
      } catch (err) {
        console.error("Modal TTS relay error", err);
        return jsonError("Failed to reach TTS backend", 502, origin);
      }
    }

    if (url.pathname === "/api/qwen-tts") {
      const maxBytes = Number(env.MAX_FILE_BYTES || "10485760");
      let form: FormData;
      try {
        form = await request.formData();
      } catch {
        return jsonError("Invalid multipart/form-data request", 400, origin);
      }
      const textRaw = form.get("text");
      const text = typeof textRaw === "string" ? textRaw.trim() : "";
      if (!text) return jsonError("テキストを入力してください。", 400, origin);
      if (text.length > 500) return jsonError("テキストは500文字以内にしてください。", 400, origin);

      const refAudio = form.get("ref_audio");
      if (!(refAudio instanceof File) || refAudio.size === 0) {
        return jsonError("見本音声（ref_audio）は必須です。", 400, origin);
      }
      if (refAudio.size > maxBytes) {
        return jsonError(
          `File too large (max ${Math.round(maxBytes / (1024 * 1024))}MB)`,
          413,
          origin,
        );
      }

      const refTextRaw = form.get("ref_text");
      const refText = typeof refTextRaw === "string" ? refTextRaw.trim() : "";
      const langRaw = form.get("language");
      const language = typeof langRaw === "string" && langRaw.trim() ? langRaw.trim() : "Japanese";

      const forwardForm = new FormData();
      forwardForm.append("text", text);
      forwardForm.append("ref_audio", refAudio, refAudio.name || "ref.wav");
      forwardForm.append("ref_text", refText);
      forwardForm.append("language", language);

      const qwenUrl = new URL("/qwen-tts", env.MODAL_ENDPOINT_URL).toString();
      const qwenAccept = request.headers.get("Accept") || "";
      const qwenWantsStream = qwenAccept.toLowerCase().includes("text/event-stream");
      console.log(`[api/qwen-tts] -> ${qwenUrl} (origin=${requestOrigin})`);
      try {
        const qwenHeaders: Record<string, string> = {
          Authorization: `Bearer ${env.MODAL_API_KEY}`,
        };
        if (qwenWantsStream) qwenHeaders["Accept"] = "text/event-stream";
        const upstream = await fetch(qwenUrl, {
          method: "POST",
          headers: qwenHeaders,
          body: forwardForm,
        });
        console.log(`[api/qwen-tts] <- ${upstream.status} (${Date.now() - requestStarted}ms)`);
        if (!upstream.ok) {
          const detail = (await upstream.text()).slice(0, 300);
          return jsonError(
            `Qwen TTS failed (${upstream.status}): ${detail}`,
            upstream.status >= 500 ? 502 : upstream.status,
            origin,
          );
        }
        const qwenContentType = upstream.headers.get("Content-Type") || "audio/wav";
        const qwenHeadersOut: Record<string, string> = {
          "Content-Type": qwenContentType,
          "Cache-Control": "no-store",
          ...(corsHeaders(origin) as Record<string, string>),
        };
        if (qwenContentType.toLowerCase().includes("text/event-stream")) {
          qwenHeadersOut["X-Accel-Buffering"] = "no";
        }
        return new Response(upstream.body, {
          status: 200,
          headers: qwenHeadersOut,
        });
      } catch (err) {
        console.error("Modal Qwen TTS relay error", err);
        return jsonError("Failed to reach Qwen TTS backend", 502, origin);
      }
    }

    const maxBytes = Number(env.MAX_FILE_BYTES || "10485760");
    if (!Number.isSafeInteger(maxBytes) || maxBytes <= 0) {
      return jsonError("Server misconfigured", 500, origin);
    }
    // Bound the entire multipart body, including requests without Content-Length.
    const maxBodyBytes = maxBytes + 65536;
    const length = request.headers.get("Content-Length");
    if (length && Number(length) > maxBodyBytes) {
      return jsonError("Request too large", 413, origin);
    }
    const reader = request.body?.getReader();
    if (!reader) return jsonError("Request body is required", 400, origin);
    const chunks: ArrayBuffer[] = [];
    let total = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > maxBodyBytes) {
        await reader.cancel();
        return jsonError("Request too large", 413, origin);
      }
      chunks.push(new Uint8Array(value).buffer);
    }
    let form: FormData;
    try {
      form = await new Response(new Blob(chunks), {
        headers: { "Content-Type": request.headers.get("Content-Type") || "" },
      }).formData();
    } catch {
      return jsonError("Invalid multipart/form-data request", 400, origin);
    }

    // Optional Turnstile verification (active when TURNSTILE_SECRET_KEY is configured)
    if (env.TURNSTILE_SECRET_KEY) {
      const token = form.get("cf-turnstile-response");
      if (typeof token !== "string" || !token) {
        return jsonError("Turnstile verification required", 400, origin);
      }
      const ip = request.headers.get("CF-Connecting-IP");
      const ok = await verifyTurnstile(env.TURNSTILE_SECRET_KEY, token, ip);
      if (!ok) {
        return jsonError("Turnstile verification failed", 403, origin);
      }
    }

    const file = form.get("file");
    if (!(file instanceof File) || file.size === 0) {
      return jsonError("Audio file is required", 400, origin);
    }

    if (file.size > maxBytes) {
      return jsonError(
        `File too large (max ${Math.round(maxBytes / (1024 * 1024))}MB)`,
        413,
        origin,
      );
    }

    const modelRaw = form.get("model");
    const model =
      typeof modelRaw === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(modelRaw)
        ? modelRaw
        : "hanazawa_v4";

    const f0upKey = Math.round(clampNumber(form.get("f0up_key"), 0, -24, 24));
    const indexRate = clampNumber(form.get("index_rate"), 0.75, 0, 1);
    const volumeEnvelope = clampNumber(form.get("volume_envelope"), 1.0, 0, 1);
    const protect = clampNumber(form.get("protect"), 0.5, 0, 0.5);

    const f0Raw = form.get("f0method");
    const f0method =
      typeof f0Raw === "string" && ALLOWED_F0_METHODS.has(f0Raw)
        ? f0Raw
        : "rmvpe";

    const forwardForm = new FormData();
    forwardForm.append("file", file, file.name || "input.wav");
    forwardForm.append("model", model);
    forwardForm.append("f0up_key", String(f0upKey));
    forwardForm.append("f0method", f0method);
    forwardForm.append("index_rate", String(indexRate));
    forwardForm.append("volume_envelope", String(volumeEnvelope));
    forwardForm.append("protect", String(protect));

    const accept = request.headers.get("Accept") || "";
    const wantsStream = accept.toLowerCase().includes("text/event-stream");

    console.log(`[api/convert] -> ${env.MODAL_ENDPOINT_URL} (origin=${requestOrigin})`);
    try {
      const upstreamHeaders: Record<string, string> = {
        Authorization: `Bearer ${env.MODAL_API_KEY}`,
      };
      if (wantsStream) {
        upstreamHeaders["Accept"] = "text/event-stream";
      }

      const upstream = await fetch(env.MODAL_ENDPOINT_URL, {
        method: "POST",
        headers: upstreamHeaders,
        body: forwardForm,
      });
      console.log(`[api/convert] <- ${upstream.status} (${Date.now() - requestStarted}ms)`);

      if (!upstream.ok) {
        const detail = (await upstream.text()).slice(0, 300);
        return jsonError(
          `Upstream conversion failed (${upstream.status}): ${detail}`,
          upstream.status >= 500 ? 502 : upstream.status,
          origin,
        );
      }

      const contentType = upstream.headers.get("Content-Type") || "video/mp4";
      const isStream = contentType.toLowerCase().includes("text/event-stream");
      const responseHeaders: Record<string, string> = {
        "Content-Type": contentType,
        "Cache-Control": "no-store",
        ...(corsHeaders(origin) as Record<string, string>),
      };
      if (isStream) {
        responseHeaders["X-Accel-Buffering"] = "no";
      } else {
        responseHeaders["Content-Disposition"] = 'attachment; filename="converted.mp4"';
      }

      return new Response(upstream.body, {
        status: 200,
        headers: responseHeaders,
      });
    } catch (err) {
      console.error("Modal relay error", err);
      return jsonError("Failed to reach inference backend", 502, origin);
    }
  },
};

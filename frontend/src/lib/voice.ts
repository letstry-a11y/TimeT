import api from "./api";

export interface AudioCapture {
  finish(): Promise<Blob>;
  cancel(): void;
}

function wave(samples: Float32Array[], inputRate: number) {
  const size = samples.reduce((n, part) => n + part.length, 0);
  if (size < inputRate / 5) throw new Error("short");
  const joined = new Float32Array(size);
  let at = 0;
  for (const part of samples) {
    joined.set(part, at);
    at += part.length;
  }
  const step = inputRate / 16000;
  const count = Math.min(60 * 16000, Math.floor(size / step));
  const out = new DataView(new ArrayBuffer(44 + count * 2));
  const tag = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) out.setUint8(offset + i, text.charCodeAt(i));
  };
  tag(0, "RIFF");
  out.setUint32(4, 36 + count * 2, true);
  tag(8, "WAVE"); tag(12, "fmt ");
  out.setUint32(16, 16, true);
  out.setUint16(20, 1, true); out.setUint16(22, 1, true);
  out.setUint32(24, 16000, true); out.setUint32(28, 32000, true);
  out.setUint16(32, 2, true); out.setUint16(34, 16, true);
  tag(36, "data"); out.setUint32(40, count * 2, true);
  for (let i = 0; i < count; i++) {
    const start = Math.floor(i * step), end = Math.max(start + 1, Math.floor((i + 1) * step));
    let sum = 0;
    for (let n = start; n < end; n++) sum += joined[n];
    const value = Math.max(-1, Math.min(1, sum / (end - start)));
    out.setInt16(44 + i * 2, Math.round(value * (value < 0 ? 32768 : 32767)), true);
  }
  return new Blob([out.buffer], { type: "audio/wav" });
}

export async function recordVoice(signal: AbortSignal): Promise<AudioCapture> {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) throw new Error("unsupported");
  const context = new AudioContext();
  const parts: Float32Array[] = [];
  let stream: MediaStream | undefined;
  let node: AudioWorkletNode | undefined;
  let ended = false;
  let finish: (() => void) | undefined;
  const stop = () => {
    ended = true;
    stream?.getTracks().forEach((track) => track.stop());
    node?.disconnect();
    if (node) node.port.onmessage = null;
    if (context.state !== "closed") void context.close().catch(() => {});
    signal.removeEventListener("abort", stop);
    finish?.();
  };
  signal.addEventListener("abort", stop, { once: true });
  try {
    if (signal.aborted) throw new Error("cancelled");
    if (!context.audioWorklet) throw new Error("unsupported");
    // Safari needs the resume call inside the user gesture.
    const resumed = context.resume();
    void resumed.catch(() => {});
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true } });
    if (signal.aborted) throw new Error("cancelled");
    await resumed;
    await context.audioWorklet.addModule(process.env.NEXT_PUBLIC_RECORDER_PATH!);
    if (signal.aborted) throw new Error("cancelled");
    const source = context.createMediaStreamSource(stream);
    node = new AudioWorkletNode(context, "journal-recorder");
    source.connect(node);
    const muted = context.createGain();
    muted.gain.value = 0;
    node.connect(muted).connect(context.destination);
    let received = 0;
    node.port.onmessage = ({ data }) => {
      if (data === "finished") { finish?.(); return; }
      if (data instanceof Float32Array && received < 60 * context.sampleRate) {
        received += data.length;
        parts.push(data);
      }
    };
    return {
      cancel: stop,
      async finish() {
        if (ended || signal.aborted) throw new Error("cancelled");
        const rate = context.sampleRate;
        try {
          await new Promise<void>((resolve) => {
            const timer = window.setTimeout(resolve, 300);
            finish = () => { window.clearTimeout(timer); resolve(); };
            node!.port.postMessage("finish");
          });
          if (signal.aborted) throw new Error("cancelled");
          return wave(parts, rate);
        } finally { stop(); }
      },
    };
  } catch (error) {
    stop();
    throw error;
  }
}

export async function transcribeVoice(audio: Blob, language: "zh" | "en", signal: AbortSignal) {
  const { data } = await api.post<{ text: string }>("/api/v1/conversation/transcribe", audio, {
    params: { language }, signal, timeout: 75000, headers: { "Content-Type": "audio/wav" },
  });
  return data.text.trim();
}

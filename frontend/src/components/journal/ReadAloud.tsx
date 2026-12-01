"use client";

import { Square, Volume2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useAuthStore } from "@/store/auth";

type Playback = "idle" | "reading" | "unsupported" | "missing-zh" | "missing-en" | "failed";
type Reader = { owner: symbol; stop: () => void };

let active: Reader | undefined;
let primed = false;

export function stopReadAloud() {
  active?.stop();
}

function textLanguage(text: string, zh: boolean) {
  const han = text.match(/[\u3400-\u9fff]/g)?.length ?? 0;
  const english = text.match(/[a-z]+/gi)?.length ?? 0;
  return (han === english ? zh : han > english) ? "zh" : "en";
}

function toggle(owner: symbol, text: string, zh: boolean, update: (state: Playback) => void) {
  const alreadyReading = active?.owner === owner;
  stopReadAloud();
  if (alreadyReading || !text.trim() || document.hidden) return;
  const engine = window.speechSynthesis;
  if (!engine || !window.SpeechSynthesisUtterance) {
    update("unsupported");
    return;
  }
  const lang = textLanguage(text, zh);
  // Split on a nearby word/sentence boundary, keeping even long, unspaced notes intact.
  const chunks = text.trim().match(new RegExp("[\\s\\S]{1,180}(?:[。！？.!?\\s]|$)|[\\s\\S]{1,180}", "gu")) ?? [];
  let voices: SpeechSynthesisVoice[];
  try {
    voices = engine.getVoices().filter(v => v.localService && v.lang.toLowerCase().split(/[-_]/)[0] === lang);
  } catch {
    update("failed");
    return;
  }
  const voice = voices.find(v => v.default) ?? voices[0];
  if (!voice) {
    update(lang === "zh" ? "missing-zh" : "missing-en");
    return;
  }

  let current: SpeechSynthesisUtterance | undefined;
  let next = 0;
  let startTimeout = 0;
  const reader: Reader = { owner, stop: () => finish("idle", true) };
  const hidden = () => { if (document.hidden) reader.stop(); };
  const unsubscribe = useAuthStore.subscribe((state, previous) => {
    if (state.sessionRevision !== previous.sessionRevision || state.user?.id !== previous.user?.id) reader.stop();
  });

  function finish(state: Playback, cancel: boolean) {
    if (active !== reader) return;
    active = undefined;
    window.clearTimeout(startTimeout);
    document.removeEventListener("visibilitychange", hidden);
    window.removeEventListener("pagehide", reader.stop);
    unsubscribe();
    if (current) current.onstart = current.onend = current.onerror = null;
    if (cancel) engine.cancel();
    update(state);
  }

  function speakNext() {
    if (active !== reader) return;
    if (next === chunks.length) { finish("idle", false); return; }
    try {
      const utterance = new window.SpeechSynthesisUtterance(chunks[next++]);
      current = utterance;
      utterance.voice = voice;
      utterance.lang = voice.lang;
      utterance.onstart = () => { if (current === utterance) window.clearTimeout(startTimeout); };
      utterance.onend = () => {
        if (active !== reader || current !== utterance) return;
        window.clearTimeout(startTimeout);
        speakNext();
      };
      utterance.onerror = () => { if (current === utterance) finish("failed", false); };
      // Some devices silently decline a request without sending an error.
      startTimeout = window.setTimeout(() => finish("failed", true), 8000);
      engine.speak(utterance);
    } catch { finish("failed", true); }
  }

  active = reader;
  document.addEventListener("visibilitychange", hidden);
  window.addEventListener("pagehide", reader.stop);
  update("reading");
  speakNext();
}

const errors = {
  unsupported: ["这个浏览器暂不支持朗读。", "This browser does not support read-aloud."],
  "missing-zh": ["设备还没有可用的中文语音。请在系统语音设置中下载中文语音，再点朗读。", "No local Chinese voice is available. Download one in your device’s speech settings, then try again."],
  "missing-en": ["设备还没有可用的英文语音。请在系统语音设置中下载英文语音，再点朗读。", "No local English voice is available. Download one in your device’s speech settings, then try again."],
  failed: ["设备未能完成朗读，可以点按重试。", "Playback failed. Tap to try again."],
};

type ReadAloudProps = { text: string; kind: "reply" | "insight"; zh: boolean; disabled?: boolean };

export function ReadAloud({ text, kind, zh, disabled }: ReadAloudProps) {
  const [owner] = useState(() => Symbol("reader"));
  const [state, setState] = useState<Playback>("idle");
  useEffect(() => {
    if (!primed) {
      primed = true;
      // The first call can start loading the device's voice list.
      try { window.speechSynthesis?.getVoices(); } catch { /* Retry on tap. */ }
    }
    return () => { if (active?.owner === owner) active.stop(); };
  }, [owner, text]);

  if (!text.trim()) return null;
  const reading = state === "reading";
  const action = reading ? (zh ? "停止朗读" : "Stop reading")
    : kind === "insight" ? (zh ? "朗读心得" : "Read insight aloud") : (zh ? "朗读回复" : "Read reply aloud");
  return <span className="inline-flex max-w-full flex-col items-start">
    <button type="button" disabled={disabled} className="inline-flex min-h-[44px] items-center gap-1.5 rounded px-1 text-sm text-primary-600 disabled:opacity-50"
      onClick={() => toggle(owner, text, zh, setState)}>
      {reading ? <Square size={15} aria-hidden="true" /> : <Volume2 size={15} aria-hidden="true" />}{action}
    </button>
    {state !== "idle" && state !== "reading" && <span role="status" className="text-sm text-gray-600">{errors[state][zh ? 0 : 1]}</span>}
  </span>;
}

"use client";

import { newRequestId } from "@/lib/requestId";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowUp, BookOpen, CalendarDays, Check, CornerDownLeft, Mic, Clock, Square, X } from "lucide-react";
import axios from "axios";
import api from "@/lib/api";
import { KnowledgeSource, sourceLink } from "@/lib/knowledge";
import { name as periodName, periods, type Period } from "@/lib/journal";
import { formatTimeOnly } from "@/lib/utils";
import { useTimeTrackerChanges } from "@/lib/useTimeTrackerChanges";
import { recordVoice, transcribeVoice, AudioCapture } from "@/lib/voice";
import { ReadAloud, stopReadAloud } from "@/components/journal/ReadAloud";
import { useTranslation } from "@/i18n";
import { useAuthStore } from "@/store/auth";
import { useChatUpdates } from "./useChatUpdates";
import { BindingPicker, codexPath, type ChatBinding, useChatBinding } from "./CodexBinding";
import { CodexTurns, useBoundMessages, type CodexTurn } from "./CodexThread";
import "./conversation.css";

type Context = {
  context_node_id?: string | null;
  context_source_type?: "timelog" | "activity" | null;
  context_source_id?: string | null;
};
type Payload = Context & { client_message_id: string; text: string; reply_to_id?: number | null };
type Message = {
  id: number; client_message_id: string; text: string; created_at: string;
  reply: Context & { status: "answer" | "clarify" | "saved"; message: string; links: { href: string; label: string }[] };
};
type History = { items: Message[]; has_more: boolean };
type Draft = { text: string; context: Context; pending: Payload | null; lastReceipt?: { id: number; at: string } };
const path = "/api/v1/conversation/messages";
const uuid = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const internal = /^\/(conversation|knowledge|dashboard|tracker|goals|reviews|overview|visions|reports|deliverables)\/?([?#]|$)/;

function mergeMessages(a: Message[], b: Message[]) {
  return Array.from(new Map([...a, ...b].map((m) => [m.id, m])).values()).sort((x, y) => x.id - y.id);
}

function contextOf(query: URLSearchParams): Context {
  const node = query.get("around") || query.get("node");
  const source = query.get("source_id"), type = query.get("source_type");
  return {
    ...(node && uuid.test(node) ? { context_node_id: node } : {}),
    ...(source && uuid.test(source) && (type === "activity" || type === "timelog")
      ? { context_source_type: type, context_source_id: source } : {}),
  };
}

function RecordingClock() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const start = Date.now();
    const interval = window.setInterval(() => setSeconds(Math.floor((Date.now() - start) / 1000)), 500);
    return () => window.clearInterval(interval);
  }, []);
  return <time aria-hidden="true">{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")} / 1:00</time>;
}

function Chat({ account, query, route, updates, focusId }: { account: string; query: string; route: ReturnType<typeof useChatBinding>;
  updates: ReturnType<typeof useChatUpdates> & { open: () => Promise<void> }; focusId: string | null }) {
  const binding = route.temporary ?? route.state?.binding;
  const boundId = binding?.id;
  const canSend = !route.unavailable && (!binding || route.state?.online);
  const { isZh: zh } = useTranslation();
  const words = (cn: string, en: string) => zh ? cn : en;
  const [origin] = useState(() => contextOf(new URLSearchParams(query)));
  const search = new URLSearchParams(query);
  const compose = search.get("compose");
  const period = search.get("kind") as Period;
  const day = search.get("day") || "";
  const reviewStart = compose === "review" && periods.includes(period) && /^\d{4}-\d{2}-\d{2}$/.test(day)
    ? (zh ? "查看 " + day + " 所在" + (period === "five_year" ? "五年周期" : periodName(period, true)) + "的复盘" :
      "Review the " + (period === "five_year" ? "five-year period" : period) + " of " + day) : "";
  const rewardYear = compose === "rewards" && /^[1-9]\d{3}$/.test(search.get("year") || "") ? search.get("year") : null;
  const bookTemplate = zh ? "添加书《》" : "Add a book: “”";
  const topicTemplate = zh ? "建立主题 " : "Create topic ";
  function initialText() {
    switch (compose) {
      case "book": return bookTemplate;
      case "topic": return topicTemplate;
      case "reading-history": return words("从历史阅读记录找书", "Find books in my reading history");
      case "extract": return words("从这条记录提炼一条经验", "Reflect on this record");
      case "review": return reviewStart;
      case "rewards": return rewardYear ? words("查看 " + rewardYear + " 年可领取奖励的目标", "Show reward-eligible goals for " + rewardYear) : "";
      default: return "";
    }
  }
  const [key] = useState(() => "timet-chat:" + account + ":" + (binding ? "codex:" + JSON.stringify([binding.project_id, binding.thread_id]) + ":" : "") + (origin.context_node_id || "") + ":" + (origin.context_source_id || "") + ":" + (compose || "") + (reviewStart ? ":" + period + ":" + day : rewardYear ? ":" + rewardYear : ""));
  const [draft, setDraft] = useState<Draft>(() => {
    try {
      const cached = JSON.parse(sessionStorage.getItem(key) || "null");
      if (cached && typeof cached.text === "string" && cached.context && typeof cached.context === "object"
        && (!cached.pending || (uuid.test(cached.pending.client_message_id) && typeof cached.pending.text === "string"))) return cached;
    } catch { /* Storage may be disabled. */ }
    return { text: initialText(), context: origin, pending: null };
  });
  const [messages, setMessages] = useState<Message[]>([]);
  const [more, setMore] = useState(false);
  const [history, setHistory] = useState<"loading" | "ready" | "error">("loading");
  const [revision, reload] = useState(0);
  const [paging, setPaging] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [voice, setVoice] = useState<"idle" | "request" | "recording" | "transcribing">("idle");
  const [nodeTitle, setNodeTitle] = useState("");
  const [source, setSource] = useState<KnowledgeSource | null>(null);
  const [sourceMissing, setSourceMissing] = useState(false);
  const [unseen, setUnseen] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const [syncFailed, setSyncFailed] = useState(false);
  const cursor = useRef<number | null>(null);
  const fetchingNew = useRef(false);
  const needAnotherRead = useRef(false);
  const lifetime = useRef(new AbortController());
  const audioTask = useRef<AbortController | null>(null);
  const capture = useRef<AudioCapture | null>(null);
  const timer = useRef(0);
  const lock = useRef(false);
  const awaiting = useRef(draft.pending);
  const end = useRef<HTMLDivElement>(null);
  const shell = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const jump = useRef(false);
  const follow = useRef(true);
  const focused = useRef<string | null>(null);

  useEffect(() => {
    const viewport = window.visualViewport;
    const frame = shell.current;
    if (!viewport || !frame || !navigator.maxTouchPoints) return;
    // WebKit can pan the visual viewport as well as shrink it when editing.
    let scheduled = 0;
    function fit() {
      if (!viewport || !frame) return;
      if (viewport.scale === 1 && viewport.height > 0) {
        frame.style.setProperty("--chat-visible-height", viewport.height + "px");
        frame.style.setProperty("--chat-visible-top", viewport.offsetTop + "px");
        if (follow.current && list.current) list.current.scrollTop = list.current.scrollHeight;
      }
    }
    function schedule() {
      cancelAnimationFrame(scheduled);
      scheduled = requestAnimationFrame(fit);
    }
    fit();
    viewport.addEventListener("resize", schedule);
    viewport.addEventListener("scroll", schedule);
    window.addEventListener("pageshow", schedule);
    return () => {
      cancelAnimationFrame(scheduled);
      viewport.removeEventListener("resize", schedule);
      viewport.removeEventListener("scroll", schedule);
      window.removeEventListener("pageshow", schedule);
      frame.style.removeProperty("--chat-visible-height");
      frame.style.removeProperty("--chat-visible-top");
    };
  }, []);


  const acknowledgeCodex = useCallback((row: CodexTurn) => {
    if (row.client_message_id !== awaiting.current?.client_message_id) return;
    awaiting.current = null;
    jump.current = true;
    setAnnouncement(row.reply ?? "");
    setDraft(prev => prev.pending?.client_message_id === row.client_message_id
      ? { text: "", context: prev.context, pending: null } : prev);
    setError("");
  }, []);
  const track = updates.track;
  const trackTurn = useCallback((row: CodexTurn) => { if (binding) track(binding, row); }, [binding, track]);
  const codex = useBoundMessages(boundId, route.temporary, draft.pending?.client_message_id, acknowledgeCodex, trackTurn);

  useEffect(() => {
    if (compose === "book" && input.current?.value === bookTemplate) {
      input.current.setSelectionRange(bookTemplate.length - 1, bookTemplate.length - 1);
    }
  }, [compose, bookTemplate]);

  useEffect(() => {
    lifetime.current = new AbortController();
    return () => { lifetime.current.abort(); };
  }, []);
  useEffect(() => {
    try {
      if (draft.text || draft.pending || draft.context.context_node_id || draft.context.context_source_id) {
        sessionStorage.setItem(key, JSON.stringify(draft));
      } else sessionStorage.removeItem(key);
    } catch { /* The composer also works in memory. */ }
  }, [draft, key]);

  const addReceipt = useCallback((rows: Message[]) => {
    const received = rows.find((m) => m.client_message_id === awaiting.current?.client_message_id);
    if (received) { setAnnouncement(received.reply.message); awaiting.current = null; }
    setMessages((prev) => mergeMessages(prev, rows));
    setDraft((prev) => {
      const received = rows.find((m) => m.client_message_id === prev.pending?.client_message_id);
      if (!received) return prev;
      return {
        text: "", pending: null, context: prev.context,
        lastReceipt: { id: received.id, at: received.created_at },
      };
    });
  }, []);

  useEffect(() => {
    const ctl = new AbortController();
    if (boundId) return;
    setHistory("loading");
    api.get<History>(path, { params: { limit: 30 }, signal: ctl.signal }).then(({ data }) => {
      jump.current = true;
      cursor.current = data.items[data.items.length - 1]?.id ?? 0;
      addReceipt(data.items);
      setMore(data.has_more); setHistory("ready");
    }).catch(() => { if (!ctl.signal.aborted) setHistory("error"); });
    return () => ctl.abort();
  }, [revision, addReceipt, boundId]);

  const syncHistory = useCallback(async () => {
    if (cursor.current === null) return;
    if (fetchingNew.current) { needAnotherRead.current = true; return; }
    fetchingNew.current = true;
    try {
      do {
        needAnotherRead.current = false;
        const { data }: { data: History } = await api.get<History>(path, {
          params: { after: cursor.current, limit: 50 }, signal: lifetime.current.signal,
        });
        if (lifetime.current.signal.aborted) return;
        if (data.items.length) {
          const scroll = list.current;
          if (scroll && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 110) jump.current = true;
          else setUnseen(true);
          addReceipt(data.items);
          cursor.current = data.items[data.items.length - 1].id;
          if (data.has_more) needAnotherRead.current = true;
        }
        setSyncFailed(false);
      } while (needAnotherRead.current && !lifetime.current.signal.aborted);
    } catch {
      if (!lifetime.current.signal.aborted) setSyncFailed(true);
    } finally { fetchingNew.current = false; }
  }, [addReceipt]);
  useTimeTrackerChanges(boundId ? [] : ["conversation"], syncHistory);

  useEffect(() => {
    if (boundId && focusId && focused.current !== focusId) {
      const message = document.getElementById("receipt-" + focusId);
      if (message) { message.scrollIntoView({block: "center"}); focused.current = focusId; return; }
    }
    if (!jump.current && !(boundId && follow.current)) return;
    jump.current = false;
    end.current?.scrollIntoView({ block: "end" });
  }, [messages, codex.items, codex.native, boundId, focusId]);

  useEffect(() => {
    setNodeTitle("");
    const id = draft.context.context_node_id;
    if (!id) return;
    const ctl = new AbortController();
    api.get<{ title: string }>("/api/v1/knowledge/nodes/" + id, { signal: ctl.signal })
      .then(({ data }) => { if (!ctl.signal.aborted) setNodeTitle(data.title); }).catch(() => {});
    return () => ctl.abort();
  }, [draft.context.context_node_id]);

  const { context_source_type: sourceType, context_source_id: sourceId } = draft.context;
  useEffect(() => {
    const type = sourceType, id = sourceId;
    setSource(null); setSourceMissing(false);
    if (!type || !id) return;
    const ctl = new AbortController();
    api.get<KnowledgeSource>(`/api/v1/knowledge/sources/${type}/${id}`, { signal: ctl.signal })
      .then(({ data }) => { if (!ctl.signal.aborted) setSource(data); })
      .catch(() => { if (!ctl.signal.aborted) setSourceMissing(true); });
    return () => ctl.abort();
  }, [sourceType, sourceId]);

  const cancelVoice = useCallback(() => {
    window.clearTimeout(timer.current);
    audioTask.current?.abort();
    audioTask.current = null;
    capture.current?.cancel(); capture.current = null;
    setVoice("idle");
  }, []);
  useEffect(() => {
    const hidden = () => { if (document.hidden) cancelVoice(); };
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", cancelVoice);
    return () => {
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", cancelVoice);
      cancelVoice();
    };
  }, [cancelVoice]);

  async function finishVoice() {
    window.clearTimeout(timer.current);
    const recorder = capture.current, ctl = audioTask.current;
    if (!recorder || !ctl) return;
    capture.current = null;
    setVoice("transcribing");
    try {
      const audio = await recorder.finish();
      const words = await transcribeVoice(audio, zh ? "zh" : "en", ctl.signal);
      if (!words) throw new Error("empty");
      if (!ctl.signal.aborted) {
        setDraft((prev) => ({
          ...prev, text: prev.text === bookTemplate
            ? bookTemplate.slice(0, -1) + words + bookTemplate.slice(-1)
            : [prev.text.trim(), words].filter(Boolean).join(" "),
        }));
        input.current?.focus();
      }
    } catch {
      if (!ctl.signal.aborted) setError(words("没有取得转写文字。可以再录一次或直接输入。", "No transcript was available. Try again or type your message."));
    } finally {
      if (audioTask.current === ctl) { audioTask.current = null; setVoice("idle"); }
    }
  }
  async function beginVoice() {
    if (audioTask.current || lock.current || draft.pending) return;
    stopReadAloud();
    const ctl = new AbortController();
    audioTask.current = ctl; setVoice("request"); setError("");
    try {
      const recording = await recordVoice(ctl.signal);
      if (ctl.signal.aborted) { recording.cancel(); return; }
      capture.current = recording; setVoice("recording");
      timer.current = window.setTimeout(() => void finishVoice(), 60000);
    } catch (e) {
      if (!ctl.signal.aborted) {
        setError(e instanceof Error && e.name === "NotAllowedError"
          ? words("可在系统或浏览器设置中允许麦克风，或直接输入。", "Allow microphone access in system or browser settings, or type your message.")
          : words("这个浏览器暂时无法录音。可以使用键盘听写或输入。", "Audio capture is unavailable. You can use keyboard dictation or type."));
        setVoice("idle"); audioTask.current = null;
      }
    }
  }

  const incomplete = !draft.text.trim() || draft.text === bookTemplate || draft.text.trim() === topicTemplate.trim();
  async function send() {
    if (lock.current || audioTask.current || incomplete || !canSend) return;
    if (boundId && draft.pending && codex.missing !== draft.pending.client_message_id) {
      codex.check();
      return;
    }
    if (!draft.pending && draft.text.trim().length > 4000) {
      setError(words("请将这条消息缩短到 4000 字以内。", "Keep each message within 4,000 characters.")); return;
    }
    const latest = messages[messages.length - 1];
    const reference = draft.lastReceipt ?? (!origin.context_node_id && !origin.context_source_id && latest
      ? { id: latest.id, at: latest.created_at } : null);
    const replyTo = reference && Date.now() - Date.parse(reference.at) < 12 * 3600000 ? reference.id : null;
    const linkedContext = boundId && !draft.pending ? [
      draft.context.context_node_id ? "/knowledge?node=" + draft.context.context_node_id : "",
      sourceHref || (sourceId ? sourceType + " " + sourceId : ""),
    ].filter(Boolean) : [];
    const text = linkedContext.length
      ? draft.text.trim() + "\n\nTimeTracker · " + linkedContext.join(" · ")
      : draft.text.trim();
    if (!draft.pending && text.length > 4000) {
      setError(words("消息加上关联记录后超过 4000 字，请缩短文字。", "Shorten your message to leave room for the linked record.")); return;
    }
    const payload = draft.pending ?? {
      ...draft.context, text, reply_to_id: replyTo, client_message_id: newRequestId(),
    };
    const next = { ...draft, pending: payload };
    // Save the request identifier before network I/O so a reload can safely retry it.
    try { sessionStorage.setItem(key, JSON.stringify(next)); } catch { /* Memory copy remains available. */ }
    awaiting.current = payload;
    lock.current = true; setAnnouncement(""); setSending(true); setDraft(next); setError("");
    try {
      if (boundId) {
        await codex.send(payload.client_message_id, payload.text, lifetime.current.signal);
        return;
      }
      const { data } = await api.post<Message>(path, payload, { signal: lifetime.current.signal, timeout: 35000 });
      jump.current = true;
      addReceipt([data]);
    } catch (e) {
      if (!lifetime.current.signal.aborted) {
        const code = axios.isAxiosError(e) ? e.response?.status : undefined;
        // Only our typed rejection proves the Mac did not receive this message.
        // A proxy 503 can also follow a successful dispatch; keep the original ID then.
        const reason = axios.isAxiosError(e) ? e.response?.data?.detail?.code : undefined;
        if (boundId && code === 503 && (reason === "inbox_unavailable" || reason === "codex_offline")) {
          codex.discardReservation(payload.client_message_id);
          awaiting.current = null;
          setDraft(prev => ({ ...prev, pending: null }));
          setError(reason === "inbox_unavailable"
            ? words("未发送，草稿已保留。Mac 的聊天发件目录暂时不可写。", "Message not sent. Your draft is saved. The Mac’s chat inbox is not writable.")
            : words("未发送，草稿已保留。Mac 恢复连接后点发送。", "Message not sent. Your draft is saved. Send when the Mac reconnects."));
          void route.refresh();
        } else if (code === 422 || code === 409 || code === 404 || code === 403) {
          awaiting.current = null;
          setDraft((prev) => ({ ...prev, pending: null }));
          if (code === 409 || code === 403) void route.refresh();
          setError(words("请核对当前聊天和消息内容后再发送。", "Check the current chat and your message before sending again."));
        } else {
          if (boundId) codex.check();
          setError(words("还没收到回执。正在核对同一条消息。", "No receipt yet. Checking the same message."));
        }
      }
    } finally {
      lock.current = false;
      if (!lifetime.current.signal.aborted) setSending(false);
    }
  }
  async function older() {
    if (paging || !messages[0]) return;
    setPaging(true); setError("");
    const height = list.current?.scrollHeight ?? 0;
    try {
      const { data } = await api.get<History>(path, { params: { limit: 30, before: messages[0].id }, signal: lifetime.current.signal });
      setMessages((prev) => mergeMessages(prev, data.items)); setMore(data.has_more);
      requestAnimationFrame(() => { if (list.current) list.current.scrollTop += list.current.scrollHeight - height; });
    } catch { if (!lifetime.current.signal.aborted) setError(words("更早的对话读取失败，可以重试。", "Earlier messages could not be loaded.")); }
    finally { if (!lifetime.current.signal.aborted) setPaging(false); }
  }

  const cn = draft.context;
  const sourceHref = source ? sourceLink(source) : null;
  const sourceLabel = source && source.available
    ? [source.day, formatTimeOnly(source.start_time || undefined) + "–" + formatTimeOnly(source.end_time || undefined), source.note].filter(Boolean).join(" · ")
    : sourceMissing ? words("关联记录暂时无法读取", "Linked record unavailable") : words("关联实际时间记录", "Linked time record");
  const microphone = voice === "request" ? words("等待麦克风", "Waiting for microphone") :
    voice === "recording" ? words("停止并转写", "Stop and transcribe") :
    voice === "transcribing" ? words("正在转写", "Transcribing") : words("语音输入", "Dictate");
  const verifyingReceipt = Boolean(boundId && draft.pending && codex.missing !== draft.pending.client_message_id);
  function composerHint() {
    if (verifyingReceipt) return words("正在核对回执…", "Checking the receipt…");
    if (!canSend) {
      if (binding && !route.unavailable && route.state?.unavailable_reason === "inbox_unavailable") {
        return words("Mac 的聊天发件目录暂时不可写。恢复后可手动发送。", "The Mac’s chat inbox is not writable. Send when it becomes available.");
      }
      if (binding && route.state?.host_online && !route.unavailable && !route.state.online) {
        return words("当前聊天不可用，点上方聊天名称重新选择。", "This chat is unavailable. Tap its name above to choose another.");
      }
      return words("连接恢复后，点 ↑ 发送草稿。", "When reconnected, tap ↑ to send your draft.");
    }
    if (sending) return words("正在核对并处理…", "Checking your message…");
    if (draft.pending) return words("还未查到回执，可点 ↑ 重试同一条消息。", "No receipt yet. Tap ↑ to retry the same message.");
    return words("语音转成草稿，核对后点 ↑ 发送。", "Dictation creates a draft. Review it, then tap ↑ to send.");
  }
  return (
    <div className="chat-shell" ref={shell}>
      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">{announcement}</div>
      <header className="chat-bar"><div className="chat-brand"><Clock size={22} aria-hidden="true"/><span>TimeTracker</span></div>
        <nav><Link href="/dashboard"><CalendarDays size={16}/>{words("今日", "Today")}</Link><Link href="/knowledge"><BookOpen size={16}/>{words("知识树", "Library")}</Link>
          <Link href="/dashboard" onClick={() => { cancelVoice(); stopReadAloud(); }} aria-label={words("关闭对话，回到今日手帐", "Close conversation and open journal")}><X size={20}/></Link></nav>
      </header>
      {route.state && <BindingPicker state={route.state} unavailable={route.unavailable} zh={zh} accept={route.accept} refresh={route.refresh} temporary={route.temporary} switchTo={route.switchTo}/>}
      {updates.notice && <button className="chat-more" type="button" onClick={() => void updates.open().catch(() => {
        setError(words("暂时无法打开这段聊天。", "This chat is currently unavailable."));
      })}>{updates.notice.target.thread_name} · {words("查看新回执", "View update")}</button>}
      <div ref={list} className="chat-scroll" onScroll={() => {
        const scroll = list.current;
        if (scroll) {
          follow.current = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 90;
          if (follow.current) setUnseen(false);
        }
      }}>
        <div className="chat-thread">
          <h1 className={binding ? "sr-only" : undefined}>{binding ? binding.thread_name : words("记录对话", "Journal conversation")}</h1>
          {binding ? <>
            {codex.failed && <p role="alert">{words("暂时读不到聊天回执。", "Chat receipts are unavailable.")} <button onClick={codex.check}>{words("再查一次", "Check again")}</button></p>}
            {codex.loaded && codex.nativeReady && !codex.items.length && !codex.native.length && !codex.failed && <p className="chat-bound-empty">
              {words("这段聊天还没有消息。", "This chat has no messages yet.")}
            </p>}
            {codex.nativeFailed && <p role="status">{words("暂时无法同步桌面历史。", "Desktop history is unavailable.")} <button onClick={codex.check}>{words("重试", "Retry")}</button></p>}
            <CodexTurns native={codex.native} items={codex.items} zh={zh} speakingDisabled={voice !== "idle"}/>
          </> : <>
          {history === "loading" && <p role="status">{words("正在读取对话…", "Loading conversation…")}</p>}
          {history === "error" && <p role="alert">{words("暂时读不到历史对话。", "Conversation history is unavailable.")} <button onClick={() => reload((v) => v + 1)}>{words("重试", "Retry")}</button></p>}
          {more && <button className="chat-older" disabled={paging} onClick={older}>{words("查看更早的对话", "Earlier messages")}</button>}
          {history === "ready" && !messages.length && <div className="chat-welcome">
            <h2>{words("今天想记下什么？", "What would you like to remember?")}</h2>
            <p>{words("可以记一段时间、把书放进主题，或留下工作中的一个发现。", "Log some time, place a book in a topic, or keep a lesson from your work.")}</p>
            <div>{[
              {label: words("记一本书", "Add a book"), text: bookTemplate},
              {label: words("查看今日记录", "Today's records"), text: words("查看今天的记录", "Show today's records")},
              {label: words("查看书架", "My bookshelf"), text: words("查看书架", "Show my bookshelf")},
            ].map((item) => <button key={item.label} disabled={!!draft.pending || sending} onClick={() => {
              setDraft((d) => ({ ...d, text: item.text }));
              input.current?.focus();
              if (item.text === bookTemplate) requestAnimationFrame(() => input.current?.setSelectionRange(bookTemplate.length - 1, bookTemplate.length - 1));
            }}>{item.label}</button>)}</div>
          </div>}
          {messages.map((m, i) => {
            const date = (stamp: string) => new Date(stamp).toLocaleDateString(zh ? "zh-CN" : "en-GB", { timeZone:"Asia/Shanghai", year:"numeric", month:"short", day:"numeric" });
            return <article key={m.id} className="chat-turn">
              {(i === 0 || date(m.created_at) !== date(messages[i-1].created_at)) && <div className="chat-date"><CalendarDays size={13}/>{date(m.created_at)}</div>}
              <div className="chat-user"><span className="sr-only">{words("你说", "You")}</span>{m.text}</div>
              <div className="chat-reply"><div className="chat-label">{m.reply.status === "saved" ? <Check size={14}/> : <CornerDownLeft size={14}/>}
                {m.reply.status === "saved" ? words("已记录", "Saved") : m.reply.status === "clarify" ? words("需要确认", "Clarification") : words("时间助手", "Journal assistant")}
                <ReadAloud text={m.reply.message} kind="reply" zh={zh} disabled={voice !== "idle"}/></div>
                <p>{m.reply.message}</p>{m.reply.links.filter((l) => internal.test(l.href)).map((l) => <Link key={l.href + l.label} href={l.href}>{l.label}</Link>)}</div>
            </article>;
          })}
          </>}
          <div ref={end}/>
        </div>
      </div>
      <footer className="chat-foot"><form className="chat-form" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        {unseen && <button className="chat-more" type="button" onClick={() => { end.current?.scrollIntoView(); setUnseen(false); }}>{words("查看新回复", "Show new replies")}</button>}
        {syncFailed && <button className="chat-more" type="button" onClick={syncHistory}>{words("重试同步新回复", "Retry new replies")}</button>}
        {(cn.context_node_id || cn.context_source_id) && <div className="chat-context"><div>
          {cn.context_source_id && (sourceHref ? <Link href={sourceHref}>{sourceLabel}</Link> : <span>{sourceLabel}</span>)}
          {cn.context_node_id && <Link href={`/knowledge?node=${cn.context_node_id}`}>{nodeTitle || words("关联知识条目", "Linked knowledge item")}</Link>}
        </div><button type="button" disabled={!!draft.pending} aria-label={words("清除关联", "Clear context")} onClick={() => setDraft((d) => ({ ...d, context: {}, lastReceipt: undefined }))}><X size={15}/></button></div>}
        {error && <p className="chat-notice" role="alert">{error}</p>}
        {voice !== "idle" && <div className="chat-voice-status" role="status">{voice === "recording" ? <span>{words("正在听", "Listening")} · <RecordingClock/></span> : microphone}<button type="button" onClick={cancelVoice}>{words("取消", "Cancel")}</button></div>}
        <div className="chat-input"><button type="button" className="chat-mic" aria-label={microphone} title={microphone} disabled={!!draft.pending || sending || voice === "transcribing" || voice === "request"}
          onClick={voice === "recording" ? finishVoice : beginVoice}>{voice === "recording" ? <Square size={17}/> : <Mic size={20}/>}</button>
          <textarea className="bg-transparent" ref={input} rows={2} value={draft.text} readOnly={!!draft.pending} aria-label={words("消息", "Message")}
            placeholder={cn.context_source_id ? words("记一条经验：这次我发现…", "Save a lesson: I noticed…") : words("输入或说出想记录的事…", "Type or dictate a message…")}
            onChange={(e) => { const text = e.target.value; setDraft((d) => ({ ...d, text })); }}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }}/>
          <button type="submit" className="chat-send" disabled={incomplete || sending || voice !== "idle" || !canSend} aria-label={verifyingReceipt ? words("核对回执", "Check receipt") : words("发送消息", "Send message")}><ArrowUp size={21}/></button>
        </div>
        <p className="chat-hint" data-idle={canSend && !sending && !draft.pending}>{composerHint()}</p>
      </form></footer>
    </div>
  );
}

function AccountConversation({ account, query }: { account: string; query: string }) {
  const route = useChatBinding();
  const home = route.state?.binding ?? null;
  const updates = useChatUpdates(home, route.temporary ?? home);
  const [focusId, setFocusId] = useState<string | null>(null);
  async function open() {
    const watch = updates.notice;
    if (!watch || !home) return;
    const { data } = await api.post<ChatBinding>(codexPath + "/preview", {
      expected_binding_id: home.id, project_id: watch.target.project_id, thread_id: watch.target.thread_id,
    });
    setFocusId(watch.id);
    route.switchTo(data.thread_id === home.thread_id ? null : data);
    void route.refresh();
  }
  const { isZh } = useTranslation();
  if (!route.state) return <div className="chat-shell chat-start" role="status">
    {route.unavailable ? <>{isZh ? "暂时无法确认当前聊天。" : "The current chat could not be verified."}<button onClick={route.refresh}>{isZh ? "重新连接" : "Reconnect"}</button></> : (isZh ? "正在打开对话…" : "Opening conversation…")}
  </div>;
  return <Chat key={query + ":" + (route.state.binding?.id ?? "journal") + ":" + (route.temporary?.thread_id ?? "")} account={account} query={query} route={route} updates={{...updates, open}} focusId={focusId}/>;
}

function Conversation() {
  const userId = useAuthStore((s) => s.user?.id);
  const query = useSearchParams().toString();
  return userId ? <AccountConversation key={userId} account={userId} query={query}/> : null;
}

export default function ConversationPage() {
  return <Suspense><Conversation/></Suspense>;
}

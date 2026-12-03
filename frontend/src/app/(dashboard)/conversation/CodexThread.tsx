"use client";

import axios from "axios";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { CalendarDays, Orbit } from "lucide-react";
import api from "@/lib/api";
import { ReadAloud } from "@/components/journal/ReadAloud";
import { codexPath } from "./CodexBinding";

export type CodexTurn = {
  client_message_id: string; binding_id: string; text: string;
  status: "pending" | "completed" | "failed" | "unknown"; reply: string | null;
  links: { label: string; href: string }[]; created_at: string; error?: string | null;
};
const messagePath = codexPath + "/messages";
const trustedRecord = /^\/(?:tracker\?day=\d{4}-\d{2}-\d{2}#log-|dashboard\?day=\d{4}-\d{2}-\d{2}#entry-)[0-9a-f-]{36}$/i;
const settled = (row: CodexTurn) => row.status === "completed" || row.status === "failed";

export function useBoundMessages(bindingId: string | undefined, pendingId: string | undefined, acknowledged: (row: CodexTurn) => void) {
  const [items, setItems] = useState<CodexTurn[]>([]);
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [missing, setMissing] = useState<string | null>(null);
  const rows = useRef<CodexTurn[]>([]);
  const pending = useRef(pendingId);
  useEffect(() => { pending.current = pendingId; }, [pendingId]);
  const running = useRef(false);
  const [revision, reload] = useState(0);
  const add = useCallback((incoming: CodexTurn[], dispatchConfirmed = false) => {
    const merged = new Map(rows.current.map(row => [row.client_message_id, row]));
    for (const row of incoming) {
      if (row.binding_id !== bindingId) continue;
      const previous = merged.get(row.client_message_id);
      if (previous && settled(previous) && !settled(row)) continue;
      merged.set(row.client_message_id, row);
      // History can briefly contain a reservation before a definitively offline
      // dispatch rolls it back. Only the sender's acknowledgement can clear a pending draft.
      if (dispatchConfirmed || row.status !== "pending") acknowledged(row);
    }
    rows.current = Array.from(merged.values()).sort((a, b) => a.created_at.localeCompare(b.created_at));
    if (incoming.length) setItems(rows.current);
  }, [bindingId, acknowledged]);

  const discardReservation = useCallback((id: string) => {
    const remaining = rows.current.filter(row => row.client_message_id !== id || settled(row));
    if (remaining.length !== rows.current.length) { rows.current = remaining; setItems(remaining); }
  }, []);

  useEffect(() => {
    if (!bindingId) return;
    const ctl = new AbortController();
    running.current = false;
    async function read(readList: boolean, initial = false) {
      if (running.current || (!initial && document.hidden) || ctl.signal.aborted) return;
      running.current = true;
      try {
        if (readList) {
          const { data } = await api.get<{items: CodexTurn[]}>(messagePath, {
            params: { binding_id: bindingId }, signal: ctl.signal, timeout: 9000,
          });
          if (ctl.signal.aborted) return;
          add(data.items); setLoaded(true);
        }
        const unresolved = new Set(rows.current.filter(row => !settled(row)).map(row => row.client_message_id));
        const unconfirmed = pending.current;
        if (unconfirmed && !rows.current.some(r => r.client_message_id === unconfirmed)) unresolved.add(unconfirmed);
        // A refresh or reconnect only checks existing requests. Sending always needs a tap.
        await Promise.all(Array.from(unresolved, async id => {
          try {
            const { data } = await api.get<CodexTurn>(messagePath + "/" + encodeURIComponent(id), { signal: ctl.signal, timeout: 10000 });
            if (!ctl.signal.aborted) add([data]);
          } catch (error) {
            if (axios.isAxiosError(error) && error.response?.status === 404) {
              if (!ctl.signal.aborted) {
                discardReservation(id);
                if (id === unconfirmed) setMissing(id);
              }
              return;
            }
            throw error;
          }
        }));
        if (!ctl.signal.aborted) setFailed(false);
      } catch { if (!ctl.signal.aborted) setFailed(true); }
      finally { if (!ctl.signal.aborted) running.current = false; }
    }
    const visible = () => { if (!document.hidden) void read(true); };
    void read(true, true);
    let tick = 0;
    const interval = window.setInterval(() => {
      tick++;
      if (tick % 5 === 0) void read(true);
      else if (pending.current || rows.current.some(r => !settled(r))) void read(false);
    }, 3500);
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("online", visible);
    return () => {
      ctl.abort(); window.clearInterval(interval);
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener("online", visible);
    };
  }, [bindingId, revision, add, discardReservation]);

  const send = async (client_message_id: string, text: string, signal: AbortSignal) => {
    const { data } = await api.post<CodexTurn>(messagePath, { binding_id: bindingId, client_message_id, text }, { signal, timeout: 25000 });
    if (!signal.aborted) add([data], true);
  };
  return { items, loaded, failed, missing, send, discardReservation, check: () => reload(v => v + 1) };
}

export function CodexTurns({ items, zh, speakingDisabled }: { items: CodexTurn[]; zh: boolean; speakingDisabled: boolean }) {
  const date = new Intl.DateTimeFormat(zh ? "zh-CN" : "en-GB", { timeZone: "Asia/Shanghai", year: "numeric", month: "short", day: "numeric" });
  return <>{items.map((row, index) => <article key={row.client_message_id} className="chat-turn">
    {(!index || date.format(new Date(row.created_at)) !== date.format(new Date(items[index - 1].created_at))) &&
      <div className="chat-date"><CalendarDays size={13} aria-hidden="true"/><time dateTime={row.created_at}>{date.format(new Date(row.created_at))}</time></div>}
    <div className="chat-user"><span className="sr-only">{zh ? "你说" : "You"}</span>{row.text}</div>
    <div className="chat-reply"><div className="chat-label"><Orbit size={15} aria-hidden="true"/>Codex
      {row.reply && <ReadAloud text={row.reply} zh={zh} kind="reply" disabled={speakingDisabled}/>}</div>
      {row.reply && <p>{row.reply}</p>}
      {row.status === "pending" && <p role="status">{row.error === "awaiting_desktop"
        ? (zh ? "请在 Mac 的 Codex 中查看待确认操作。" : "Review the pending action in Codex on your Mac.")
        : (zh ? "等待 Codex 回复…" : "Waiting for Codex…")}</p>}
      {row.status === "unknown" && <p role="status">{zh ? "回执待核对，请先查看原聊天。" : "Delivery is unconfirmed. Check the original chat."}</p>}
      {row.status === "failed" && <p role="status">{zh ? "本次请求失败，请在原聊天中核对。" : "The request failed. Check the original chat."}</p>}
      {row.links.filter(link => trustedRecord.test(link.href)).map(link => <Link key={link.href} href={link.href}>{link.label}</Link>)}
    </div>
  </article>)}</>;
}

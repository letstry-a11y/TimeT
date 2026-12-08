"use client";

import { useCallback, useEffect, useState } from "react";
import api from "@/lib/api";
import { codexPath, type ChatBinding } from "./CodexBinding";
import type { CodexTurn } from "./CodexThread";

type Watch = { target: ChatBinding; id: string; ready: boolean };

export function useChatUpdates(home: ChatBinding | null, current: ChatBinding | null) {
  const [watches, setWatches] = useState<Watch[]>([]);
  const track = useCallback((target: ChatBinding, row: CodexTurn) => {
    const active = row.status === "pending" || row.status === "unknown";
    setWatches(previous => {
      const found = previous.some(w => w.id === row.client_message_id);
      if (active && !found) return [...previous, {target, id: row.client_message_id, ready: false}];
      if (!active && found) return previous.filter(w => w.id !== row.client_message_id);
      return previous;
    });
  }, []);
  const background = watches.filter(w => w.target.id === home?.id && w.target.thread_id !== current?.thread_id);
  useEffect(() => {
    const pending = watches.filter(w => !w.ready && w.target.id === home?.id && w.target.thread_id !== current?.thread_id);
    if (!pending.length) return;
    const controller = new AbortController();
    let running = false;
    async function check() {
      if (running || document.hidden) return;
      running = true;
      try {
        await Promise.all(pending.map(async watch => {
          try {
            const { data } = await api.get<CodexTurn>(codexPath + "/messages/" + watch.id, {
              params: { binding_id: watch.target.id, project_id: watch.target.project_id, thread_id: watch.target.thread_id },
              signal: controller.signal, timeout: 9000,
            });
            if (!controller.signal.aborted && (data.status === "completed" || data.status === "failed")) {
              setWatches(all => all.map(w => w.id === watch.id ? {...w, ready: true} : w));
            }
          } catch { /* Retry reads when the original chat is reachable again. */ }
        }));
      } finally { running = false; }
    }
    void check();
    const timer = window.setInterval(check, 8000);
    document.addEventListener("visibilitychange", check);
    return () => { controller.abort(); window.clearInterval(timer); document.removeEventListener("visibilitychange", check); };
  }, [watches, home?.id, current?.thread_id]);
  return { track, notice: background.find(w => w.ready) };
}

"use client";

import { useEffect, useRef } from "react";
import api from "@/lib/api";
import { useAuthStore } from "@/store/auth";

import { AccountMonitor, type ChangeTopic, type Snapshot, type Subscription } from "@/lib/changeMonitor";

export type { ChangeTopic } from "@/lib/changeMonitor";
const monitors = new Map<string, AccountMonitor>();
const read = async (signal: AbortSignal) =>
  (await api.get<Snapshot>("/api/v1/changes", { signal, timeout: 8000 })).data;

export function useTimeTrackerChanges(topics: readonly ChangeTopic[], onChange: () => void) {
  const user = useAuthStore((state) => state.user?.id);
  const revision = useAuthStore((state) => state.sessionRevision);
  const callback = useRef(onChange);
  callback.current = onChange;
  const topicKey = Array.from(new Set(topics)).sort().join(",");
  useEffect(() => {
    if (!user || !topicKey) return;
    const key = user + "/" + revision;
    const monitor = monitors.get(key) ?? new AccountMonitor(read);
    monitors.set(key, monitor);
    const subscription: Subscription = {
      topics: topicKey.split(",") as ChangeTopic[],
      changed: () => callback.current(),
    };
    monitor.add(subscription);
    return () => {
      if (monitor.remove(subscription)) monitors.delete(key);
    };
  }, [user, revision, topicKey]);
}

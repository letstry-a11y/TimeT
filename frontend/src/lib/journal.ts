import { useCallback, useEffect, useRef, useState } from "react";
import api from "@/lib/api";
import { formatDuration, getBeijingNow, parseUtcDateString, parseUtcMs, toDateString } from "@/lib/utils";
import { GoalStatus } from "@/types";

export type Period = "week" | "month" | "quarter" | "year" | "five_year";
export type Life = "rest" | "travel" | "daily" | "other";
export type Category = Life | "goal";
export const periods: Period[] = ["week", "month", "quarter", "year", "five_year"];
export const lifeCategories: Life[] = ["rest", "travel", "daily", "other"];
const names: Record<Period | Category, [string, string]> = {
  week: ["周", "Week"],
  month: ["月", "Month"],
  quarter: ["季度", "Quarter"],
  year: ["年", "Year"],
  five_year: ["五年", "Five years"],
  goal: ["目标投入", "Goal time"],
  rest: ["休息", "Rest"],
  travel: ["通勤与出行", "Travel"],
  daily: ["日常生活", "Daily life"],
  other: ["其他活动", "Other activity"],
};
export function name(key: Period | Category, zh: boolean) {
  return names[key][zh ? 0 : 1];
}
export function duration(value: number, zh: boolean) {
  return formatDuration(Math.round(value), zh ? "zh-CN" : "en-US");
}
export function today() {
  return toDateString(getBeijingNow());
}
export function shiftDay(day: string, offset: number) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + offset);
  return toDateString(date);
}
export function dayLabel(
  day: string,
  zh: boolean,
  options: Intl.DateTimeFormatOptions = { month: "long", day: "numeric", weekday: "short" },
) {
  return new Date(day + "T12:00:00Z").toLocaleDateString(zh ? "zh-CN" : "en-US", {
    ...options,
    timeZone: "UTC",
  });
}
export function clockMinute(n: number) {
  return `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;
}
export function localInput(day: string, minute: number) {
  return minute === 1440 ? shiftDay(day, 1) + "T00:00" : day + "T" + clockMinute(minute);
}

export interface Entry {
  id: string;
  goal_id: string | null;
  title: string;
  category: Category;
  note: string;
  start_time: string;
  end_time: string | null;
  original_start_time?: string | null;
  original_end_time?: string | null;
  state: "actual" | "running" | "planned" | "skipped";
  is_plan: boolean;
}
export function planTiming(entry: {
  start_time: string; end_time?: string | null; original_start_time?: string | null; original_end_time?: string | null;
}, completed: boolean, zh: boolean) {
  const { start_time, end_time, original_start_time, original_end_time } = entry;
  if (!original_start_time || !original_end_time || !end_time) {
    return completed ? (zh ? "原计划时段未留存" : "Original schedule unavailable") : "";
  }
  if (!completed && parseUtcMs(start_time) === parseUtcMs(original_start_time) &&
      parseUtcMs(end_time) === parseUtcMs(original_end_time)) return "";
  const currentDay = toDateString(parseUtcDateString(start_time));
  function stamp(raw: string) {
    const value = parseUtcDateString(raw).toISOString();
    return value.slice(0, 10) === currentDay ? value.slice(11, 16) : value.slice(0, 16).replace("T", " ");
  }
  function span(start: string, end: string) {
    return stamp(start) + "–" + stamp(end) + " (" + duration((parseUtcMs(end) - parseUtcMs(start)) / 60000, zh) + ")";
  }
  const current = completed ? (zh ? "实际" : "Actual") : (zh ? "当前安排" : "Current schedule");
  return (zh ? "原计划 " : "Originally planned ") + span(original_start_time, original_end_time) +
    " · " + current + " " + span(start_time, end_time);
}
export interface FocusGoal {
  id: string;
  title: string;
  logged_hours: number;
  target_hours: number;
  recent_minutes: number;
  recent_days: number;
}
export interface JournalDay {
  day: string;
  available_start_minute: number;
  actual_minutes: number;
  goal_minutes: number;
  life_minutes: number;
  overlap_minutes: number;
  entries: Entry[];
  gaps: { start_minute: number; end_minute: number }[];
  goals: FocusGoal[];
}
export interface Reward {
  title: string;
  goal_id: string;
  reward: string;
  outcome: string;
  day: string;
}
export interface ReviewStep {
  kind: "first_entry" | "confirm_plan" | "small_session" | "repeat_or_adjust";
  title?: string;
  category?: Category;
  count?: number;
  minutes?: number;
}
export interface Review {
  kind: Period;
  start: string;
  end: string;
  as_of: string;
  partial: boolean;
  previous_start: string;
  previous_end: string;
  minutes: number;
  previous_minutes: number;
  availability?: { start_minute: number; elapsed_minutes: number; recorded_minutes: number };
  days: number;
  entries: number;
  goal_minutes: number;
  life_minutes: number;
  overlap_minutes: number;
  plans: { pending: number; completed: number; skipped: number };
  trend: { date: string; minutes: number }[];
  distribution: { key: string; title: string; category: Category; minutes: number }[];
  goals: {
    id: string;
    title: string;
    quarter: number;
    year: number;
    status: GoalStatus;
    period_minutes: number;
    target_hours: number;
  }[];
  knowledge?: {
    books: number; insights: number; linked_sources: number; item_limit: number;
    items: { id: string; kind: "book" | "insight"; title: string; registered_day: string }[];
  };
  rewards: Omit<Reward, "goal_id">[];
  deliverables?: { id: string; title: string; day: string; goal_title: string; kind: "week" | "month" }[];
  steps: ReviewStep[];
  fingerprint: string;
  evaluated_at: string;
}
export interface ArchiveHeader {
  id: string;
  kind: Period;
  start: string;
  version: number;
  created_at: string;
}
export interface Archive extends ArchiveHeader {
  report: Review;
  reflection: string;
  next_step: string;
}
export interface Preview {
  report: Review;
  latest: Archive | null;
}

export function stepText(s: ReviewStep, zh: boolean): string {
  const label = s.title || (s.category ? name(s.category, zh) : "");
  switch (s.kind) {
    case "first_entry":
      return zh
        ? "从还记得的一段活动开始，记下它的起止时间。"
        : "Start with one activity you remember and record its times.";
    case "confirm_plan":
      return zh
        ? `有 ${s.count} 项计划等待确认。挑一项核对实际时段，再决定是否计入。`
        : `Check the actual times of one of the ${s.count} unconfirmed plans.`;
    case "small_session":
      return zh
        ? `「${label}」在这段时间还没有记录。如果仍想推进，下次可以先留 15 分钟。`
        : `No time was logged for “${label}” in this period. If it still matters, try a 15-minute session.`;
    case "repeat_or_adjust":
      return zh
        ? `「${label}」记录了 ${duration(s.minutes || 0, true)}。回想哪一次最有价值，下个周期试着保留那一次的安排。`
        : `You recorded ${duration(s.minutes || 0, false)} for “${label}”. Pick a session that worked and try its timing again.`;
  }
}
export function useApiRead<T>(path: string | null, refresh: number | string = 0) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<{ path: string; revision: number; value?: T; failed?: boolean }>();
  const request = useRef(0);
  const afterWrite = useRef<{ path: string; done: Promise<void> } | null>(null);
  const read = useCallback(async (signal?: AbortSignal) => {
    if (!path) return;
    // Background refreshes for this resource share the authoritative post-write read.
    if (afterWrite.current?.path === path) return afterWrite.current.done;
    afterWrite.current = null;
    const id = ++request.current;
    try {
      const { data } = await api.get<T>(path, { signal });
      if (!signal?.aborted && request.current === id) setResult({ path, revision, value: data });
    } catch (error) {
      if (signal?.aborted || request.current !== id) return;
      setResult(last => ({ path, revision, failed: true, value: last?.path === path ? last.value : undefined }));
      throw error;
    }
  }, [path, revision]);
  const revalidate = useCallback(async () => {
    if (!path) return;
    const current = { path, done: read() };
    afterWrite.current = current;
    try {
      await current.done;
    } finally {
      if (afterWrite.current === current) afterWrite.current = null;
    }
  }, [read, path]);
  useEffect(() => {
    const controller = new AbortController();
    void read(controller.signal).catch(() => {});
    return () => controller.abort();
  }, [read, refresh]);
  const matched = result?.path === path ? result : undefined;
  return { data: matched?.value, error: !!matched?.failed, reload: () => setRevision((v) => v + 1), revalidate };
}

export function useJournal<T>(path: string | null, refresh: number | string = 0) {
  return useApiRead<T>(path ? "/api/v1/journal/" + path : null, refresh);
}

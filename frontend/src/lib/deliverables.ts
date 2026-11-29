import { dayLabel, shiftDay, today } from "@/lib/journal";
import { formatTimeOnly, getWeekDates, parseUtcDateString, toDateString } from "@/lib/utils";

export type GoalPeriod = "week" | "month";
export type DeliveryStatus = "todo" | "in_progress" | "done" | "cancelled";

export interface Deliverable {
  id: string;
  goal_id: string;
  goal_title: string;
  goal_year: number;
  goal_quarter: number;
  kind: GoalPeriod;
  period_start: string;
  title: string;
  acceptance: string;
  due_date: string | null;
  due_at: string | null;
  parent_id: string | null;
  parent_title: string | null;
  status: DeliveryStatus;
  progress_note: string | null;
  next_step: string | null;
  blocker: string | null;
  next_followup_at: string | null;
  followup_paused: boolean;
  followup_state: "pending" | "scheduled" | "sent" | "paused" | "none";
  completed_at: string | null;
}

export interface DeliverableDetail extends Deliverable {
  history: { at: string; changes: Record<string, { before: unknown; after: unknown }> }[];
  children: Deliverable[];
}

export interface DeliveryPeriod {
  kind: GoalPeriod;
  start: string;
  end: string;
  items: Deliverable[];
  habits: { goal_id: string; goal_title: string; frequency: number; unit: "days" | "sessions"; actual: number }[];
}

export function periodLink(kind: GoalPeriod, date: string, id?: string) {
  return "/deliverables?kind=" + kind + "&date=" + date + (id ? "#task-" + id : "");
}

export function itemLink(item: Deliverable) {
  return periodLink(item.kind, item.period_start, item.id);
}

export function isDay(value: string | null): value is string {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(value + "T00:00:00Z");
  return Number.isFinite(date.valueOf()) && toDateString(date) === value;
}

export function periodStart(kind: GoalPeriod, day: string) {
  if (kind === "month") return day.slice(0, 7) + "-01";
  return toDateString(getWeekDates(new Date(day + "T00:00:00Z"))[0]);
}

export function movePeriod(kind: GoalPeriod, start: string, amount: number) {
  if (kind === "week") return shiftDay(start, amount * 7);
  const date = new Date(start.slice(0, 7) + "-01T00:00:00Z");
  date.setUTCMonth(date.getUTCMonth() + amount);
  return toDateString(date);
}

export function statusText(status: DeliveryStatus, zh: boolean) {
  const names = { todo: ["待开始", "Open"], in_progress: ["进行中", "In progress"], done: ["已完成", "Done"], cancelled: ["已取消", "Cancelled"] };
  return names[status][zh ? 0 : 1];
}

export function isOpen(item: Deliverable) {
  return item.status === "todo" || item.status === "in_progress";
}

export function localMoment(iso: string, zh: boolean) {
  const day = toDateString(parseUtcDateString(iso));
  return dayLabel(day, zh, { year: "numeric", month: "short", day: "numeric" }) + " " + formatTimeOnly(iso);
}

export function dueLabel(item: Deliverable, zh: boolean) {
  if (!item.due_date) return zh ? "未设截止日" : "No deadline";
  const date = item.due_date;
  const now = today();
  let label = dayLabel(date, zh, { month: "short", day: "numeric", year: date.slice(0, 4) !== now.slice(0, 4) ? "numeric" : undefined });
  if (date === now) label = zh ? "今天" : "Today";
  if (date === shiftDay(now, 1)) label = zh ? "明天" : "Tomorrow";
  if (item.due_at) label += " " + formatTimeOnly(item.due_at);
  const due = zh ? label + "截止" : "Due " + label;
  const passed = item.due_at ? Date.parse(item.due_at) < Date.now() : date < now;
  return passed && isOpen(item) ? due + (zh ? " · 待确认" : " · awaiting confirmation") : due;
}

export function byDeadline(a: Deliverable, b: Deliverable) {
  const instant = (item: Deliverable) => item.due_at
    ? Date.parse(item.due_at)
    : item.due_date ? Date.parse(item.due_date + "T23:59:59+08:00") : Infinity;
  return instant(a) - instant(b) || a.period_start.localeCompare(b.period_start) || a.title.localeCompare(b.title);
}

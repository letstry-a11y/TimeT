"use client";

import Link from "next/link";
import { ChevronDown } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { clockMinute, duration, name, planTiming, type Entry, type JournalDay } from "@/lib/journal";
import { parseUtcDateString, parseUtcMs } from "@/lib/utils";
import styles from "./MobileDayTimeline.module.css";
import DayTimeDistribution from "./DayTimeDistribution";
import { journalEntryColors } from "./journalColors";
import type { Goal } from "@/types";

export type JournalPlanAction =
  | { type: "complete" | "undo" | "delete" }
  | { type: "edit"; start: string; end: string };

interface Props {
  value: JournalDay;
  goals: Goal[];
  zh: boolean;
  nowMs?: number;
  anchor: string;
  datePicker: ReactNode;
  onPlanAction: (entry: Entry, action: JournalPlanAction) => Promise<void>;
  onEditEntry: (entry: Entry) => void;
  onDeleteLife: (entry: Entry) => Promise<void>;
}

const fontKey = "timet:journal-large-type";
const fontEvent = "timet:journal-type";
let sessionLarge = false;
function readLarge() {
  try { return localStorage.getItem(fontKey) === "large"; } catch { return sessionLarge; }
}
function subscribeFont(listener: () => void) {
  window.addEventListener(fontEvent, listener);
  window.addEventListener("storage", listener);
  return () => {
    window.removeEventListener(fontEvent, listener);
    window.removeEventListener("storage", listener);
  };
}
function toggleFont(large: boolean) {
  sessionLarge = !large;
  try { localStorage.setItem(fontKey, sessionLarge ? "large" : "normal"); } catch { /* Session preference still works. */ }
  window.dispatchEvent(new Event(fontEvent));
}

const localStamp = (utc: string) => parseUtcDateString(utc).toISOString().slice(0, 16);
function submittedStamp(local: string, previous: string) {
  return local === localStamp(previous) ? new Date(parseUtcMs(previous)).toISOString() : local + ":00+08:00";
}
function EditTimes({ entry, zh, busy, save, close }: {
  entry: Entry; zh: boolean; busy: boolean;
  save: (action: JournalPlanAction) => void; close: () => void;
}) {
  const [start, setStart] = useState(() => localStamp(entry.start_time));
  const [end, setEnd] = useState(() => localStamp(entry.end_time!));
  const [error, setError] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const a = submittedStamp(start, entry.start_time), b = submittedStamp(end, entry.end_time!);
    if (!(Date.parse(b) > Date.parse(a))) {
      setError(zh ? "结束时间应晚于开始时间。" : "Choose an end after the start.");
      return;
    }
    if (entry.state === "actual" && Date.parse(b) > Date.now()) {
      setError(zh ? "实际记录的结束时间不能晚于现在。" : "An actual entry must end in the past.");
      return;
    }
    setError("");
    save({ type: "edit", start: a, end: b });
  };
  return <form onSubmit={submit} className={styles.editor}>
    <div className={styles.inputs}>
      <label>{zh ? "开始时间（北京）" : "Start (Beijing)"}<input type="datetime-local" required disabled={busy} value={start} onChange={event => setStart(event.target.value)} /></label>
      <label>{zh ? "结束时间（北京）" : "End (Beijing)"}<input type="datetime-local" required disabled={busy} value={end} onChange={event => setEnd(event.target.value)} /></label>
    </div>
    {error && <p role="alert">{error}</p>}
    <div className={styles.actions}><button type="submit" className={styles.primary} disabled={busy}>{zh ? "保存" : "Save"}</button><button type="button" onClick={close} disabled={busy}>{zh ? "取消" : "Cancel"}</button></div>
  </form>;
}


export default function MobileDayTimeline({ value, goals, zh, nowMs, anchor, datePicker, onPlanAction, onEditEntry, onDeleteLife }: Props) {
  const [initialNow] = useState(() => Date.now());
  const now = nowMs ?? initialNow;
  const dayStart = Date.parse(value.day + "T00:00:00+08:00");
  const colors = useMemo(() => journalEntryColors(value.entries, goals), [value.entries, goals]);
  const colorFor = (id: string) => colors.get(id)!;
  const clip = (ms: number) => Math.min(1440, Math.max(0, (ms - dayStart) / 60_000));
  const rows = value.entries.map(entry => {
    const start = clip(parseUtcMs(entry.start_time));
    const end = clip(entry.end_time ? parseUtcMs(entry.end_time) : now);
    const actualEnd = entry.state === "actual" ? Math.min(end, clip(now)) : end;
    return { entry, label: entry.note.trim() || entry.title.trim() || name(entry.category, zh),
      start, end, minutes: Math.max(0, actualEnd - start) };
  }).sort((a, b) => parseUtcMs(a.entry.start_time) - parseUtcMs(b.entry.start_time));
  const actual = rows.filter(row => row.entry.state === "actual" && row.minutes > 0);
  const ranked = [...actual].sort((a,b) => b.minutes - a.minutes);
  const rawMinutes = actual.reduce((sum, row) => sum + row.minutes, 0);
  const large = useSyncExternalStore(subscribeFont, readLarge, () => false);
  const [view, setView] = useState<"day" | "duration">("day");
  const [panel, setPanel] = useState<{id: string; type: "menu" | "edit" | "delete"} | null>(null);
  useEffect(() => {
    if (view !== "duration") return;
    const followAnchor = () => {
      const id = window.location.hash.slice(1);
      if (!/^entry-[a-f\d-]{36}$/i.test(id)) return;
      setView("day");
      setPanel(null);
      // The target is mounted on the next render, after native fragment navigation.
      window.requestAnimationFrame(() => {
        if (window.location.hash === "#" + id) document.getElementById(id)?.scrollIntoView({block:"nearest"});
      });
    };
    window.addEventListener("hashchange", followAnchor);
    window.addEventListener("popstate", followAnchor);
    return () => {
      window.removeEventListener("hashchange", followAnchor);
      window.removeEventListener("popstate", followAnchor);
    };
  }, [view]);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const [message, setMessage] = useState("");
  const [failure, setFailure] = useState("");
  const [recent, setRecent] = useState<Entry | null>(null);
  const undoEntry = recent && value.entries.find(e => e.id === recent.id && e.is_plan && e.state === "actual"
    && parseUtcMs(e.start_time) === parseUtcMs(recent.start_time)
    && e.end_time && recent.end_time && parseUtcMs(e.end_time) === parseUtcMs(recent.end_time));
  const words = (cn: string, en: string) => zh ? cn : en;
  const mutate = async (entry: Entry, action: JournalPlanAction) => {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setFailure("");
    setMessage("");
    try {
      if (action.type === "delete" && !entry.is_plan) await onDeleteLife(entry);
      else await onPlanAction(entry, action);
      if (action.type === "complete") {
        setRecent(entry);
        setMessage(words("已计入实际时间。", "Recorded as actual time."));
      } else {
        if (entry.id === recent?.id) setRecent(null);
        setMessage(action.type === "undo" ? words("已恢复为待确认计划。", "Restored to planned.")
          : action.type === "edit" ? words("时段已更新。", "Times updated.") : words("已删除。", "Deleted."));
      }
      setPanel(null);
    } catch (error) {
      setFailure(error instanceof Error && error.message ? error.message : words("更新未确认，请核对当前记录。", "Update unconfirmed. Check the current entry."));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  };
  const show = (id: string, type: "menu" | "edit" | "delete") => {
    setFailure("");
    setPanel({ id, type });
  };
  const changeView = (next: "day" | "duration") => { setView(next); setPanel(null); };
  const selectActivity = (id: string) => {
    changeView("day");
    const target = "entry-" + id;
    if (window.location.hash !== "#" + target) window.location.hash = target;
    requestAnimationFrame(() => {
      const card = document.getElementById(target);
      if (card && window.location.hash === "#" + target) {
        card.focus({ preventScroll: true });
        card.scrollIntoView({ block: "nearest" });
      }
    });
  };

  return <section className={styles.card + (large ? " " + styles.large : "")} aria-label={words("时间手帐", "Time journal")} lang={zh ? "zh-CN" : "en"}>
    <header className={styles.header}>{datePicker}
      <button className={styles.typeButton} type="button" aria-pressed={large} onClick={() => toggleFont(large)}>{words("大字", "Large text")}</button>
    </header>
    <p className={styles.total}>{words("已记录 ", "Recorded ")}<strong>{duration(value.actual_minutes, zh)}</strong>{" · "}{actual.length}{words(" 件事", actual.length === 1 ? " activity" : " activities")}</p>
    <DayTimeDistribution rows={rows} day={value.day} nowMs={now} availableStartMinute={value.available_start_minute}
      zh={zh} onSelect={selectActivity} colorFor={colorFor} />
    <div className={styles.tabs} role="group" aria-label={words("查看方式", "Journal view")}>
      <button type="button" disabled={busy} aria-pressed={view === "day"} onClick={() => changeView("day")}>{words("看经过", "Timeline")}</button>
      <button type="button" disabled={busy} aria-pressed={view === "duration"} onClick={() => changeView("duration")}>{words("看用时", "Time spent")}</button>
    </div>
    {view === "day" && !rows.length && <p className={styles.note}>{words("这一天还没有记录。", "No entries for this day yet.")}</p>}
    {view === "day" ? <ol>
      {rows.map(({entry, label, start, end, minutes}) => {
        const planned = entry.state === "planned", running = entry.state === "running";
        const manageablePlan = entry.is_plan && !!entry.goal_id && !!entry.end_time && (planned || entry.state === "actual");
        const elapsed = !!entry.end_time && parseUtcMs(entry.end_time) <= now;
        const open = panel?.id === entry.id;
        const state = planned ? (elapsed ? words("计划 · 待确认", "Plan · awaiting confirmation") : words("计划", "Planned"))
          : running ? words("计时中", "Running") : entry.state === "skipped" ? words("已跳过", "Skipped") : "";
        const timing = open && entry.is_plan && planTiming(entry, entry.state === "actual", zh);
        const source = entry.category === "goal" ? "timelog" : "activity";
        const goalLabel = entry.goal_id && entry.title.trim() !== label ? entry.title.trim() : "";
        const toggle = () => open ? setPanel(null) : show(entry.id, "menu");
        const range = <span className={styles.range}><time>{clockMinute(Math.floor(start))}</time>–<wbr/>{running && end < 1440 ? words("至今", "now") : <time>{clockMinute(Math.floor(end))}</time>}</span>;
        const parts = <><strong className={styles.label}>{label}</strong>
          <span className={styles.meta}>{range}<span className={styles.amount}>{duration(minutes, zh)}{!planned && <ChevronDown size={15} className={open ? styles.up : ""} aria-hidden="true"/>}</span></span></>;
        return <li key={entry.id} id={`entry-${entry.id}`} aria-current={anchor === `entry-${entry.id}` ? "true" : undefined}
          className={styles.slot} tabIndex={-1} data-category={entry.category} data-state={entry.state} style={colorFor(entry.id)}>
          <div className={styles.block}>
            {(state || goalLabel) && <span className={styles.kind}>{[state, goalLabel].filter(Boolean).join(" · ")}</span>}
            {planned ? parts : <button className={styles.summaryButton} disabled={busy} onClick={toggle} type="button" aria-expanded={open}
              aria-label={label + " · " + clockMinute(Math.floor(start)) + "–" + clockMinute(Math.floor(end)) + " · " + duration(minutes,zh) + words("，更多操作", ", more options")}>{parts}</button>}
            {planned && <div className={styles.quick}>
              {manageablePlan && elapsed && <button type="button" className={styles.primary} disabled={busy} onClick={() => mutate(entry, {type:"complete"})}>{words("完成", "Complete")}</button>}
              <button type="button" aria-expanded={open} disabled={busy} onClick={toggle}>{open ? words("收起", "Close") : words("更多", "More")}</button>
            </div>}
          </div>
          {open && <div className={styles.extra}>
            {panel.type === "edit" && manageablePlan && <EditTimes key={entry.id} entry={entry} zh={zh} busy={busy} close={() => setPanel(null)} save={action => mutate(entry, action)} />}
            {panel.type === "delete" && <>
              <p>{entry.state === "actual" ? words("删除这条记录及其实际时长？", "Delete this entry and its recorded time?") : words("删除这条计划？", "Delete this plan?")}</p>
              <div className={styles.actions}><button type="button" disabled={busy} onClick={() => setPanel(null)}>{words("保留", "Keep")}</button><button type="button" className={styles.danger} disabled={busy} onClick={() => mutate(entry,{type:"delete"})}>{words("确认删除", "Confirm delete")}</button></div>
            </>}
            {panel.type === "menu" && <>
              {timing && <p>{timing}</p>}
              <div className={styles.actions}>
                {entry.end_time && <button type="button" disabled={busy} onClick={() => {
                  if (manageablePlan) show(entry.id, "edit");
                  else { setPanel(null); onEditEntry(entry); }
                }}>{words("修改时间", "Edit time")}</button>}
                {(manageablePlan || entry.category !== "goal") && <button type="button" disabled={busy} className={styles.danger} onClick={() => show(entry.id,"delete")}>{words("删除", "Delete")}</button>}
                {entry.state === "actual" && <Link href={`/conversation?intent=knowledge&source_type=${source}&source_id=${entry.id}&day=${value.day}`}>{words("记心得", "Save a lesson")}</Link>}
                {running && <Link href="/tracker">{words("打开计时器", "Open timer")}</Link>}
              </div>
            </>}
          </div>}
        </li>;
      })}
    </ol> : ranked.length ? <div>
      <div className={styles.bar} aria-hidden="true">{ranked.map(row => <i key={row.entry.id} style={{...colorFor(row.entry.id), flex:row.minutes}}/>)}</div>
      <ol className={styles.ranks}>{ranked.map(({entry,label,start,end,minutes}) =>
        <li key={entry.id} style={colorFor(entry.id)}><strong className={styles.label}>{label}</strong>
          <div className={styles.meta}><span className={styles.range}><time>{clockMinute(Math.floor(start))}</time>–<wbr/><time>{clockMinute(Math.floor(end))}</time></span><span>{duration(minutes,zh)} · {Math.round(minutes/rawMinutes*100)}%</span></div>
        </li>)}</ol>
    </div> : <p className={styles.note}>{words("确认一段实际时间后，可在这里查看用时分布。", "Confirm an activity to see its share of recorded time.")}</p>}
    {value.overlap_minutes > 0 && <p className={styles.note}>{words("当天总时长已扣除重叠的 ", "The day total excludes ")}{duration(value.overlap_minutes,zh)}{words("。各活动占比按各自记录时长计算。", " of overlap. Shares use individual recorded durations.")}</p>}
    <div className={styles.feedback}><p role="status">{message}</p>
      {undoEntry && <button type="button" disabled={busy} onClick={() => mutate(undoEntry,{type:"undo"})}>{words("撤销完成", "Undo completion")}</button>}
    </div>
    {failure && <p role="alert" className={styles.error}>{failure}</p>}
  </section>;
}

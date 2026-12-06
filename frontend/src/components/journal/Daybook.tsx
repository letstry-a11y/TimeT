"use client";

import { useEffect, useRef, useState } from "react";
import axios from "axios";
import Link from "next/link";
import {
  ArrowRight,
  BookOpen,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  Clock3,
  Coffee,
  Compass,
  Gift,
  Plus,
  Timer,
} from "lucide-react";
import { useTranslation } from "@/i18n";
import { useAuthStore } from "@/store/auth";
import { useTimeTrackerChanges } from "@/lib/useTimeTrackerChanges";
import { useRecordAnchor } from "@/hooks/useRecordAnchor";
import { useGoals } from "@/hooks/useGoals";
import api, { timelogApi } from "@/lib/api";
import { parseUtcMs } from "@/lib/utils";
import {
  JournalDay,
  Entry,
  Preview,
  clockMinute,
  dayLabel,
  duration,
  localInput,
  shiftDay,
  today,
  useJournal,
} from "@/lib/journal";
import NextDeliverable from "./NextDeliverable";
import MobileDayTimeline, { type JournalPlanAction } from "./MobileDayTimeline";
import CaptureDialog, { Capture, inputTime } from "./CaptureDialog";


export default function Daybook() {
  const { isZh: zh } = useTranslation();
  const words = (cn: string, en: string) => (zh ? cn : en);
  const [day, setDay] = useState(today);
  const { goals: quarterGoals } = useGoals({
    year: Number(day.slice(0, 4)), quarter: Math.ceil(Number(day.slice(5, 7)) / 3), include_archived: true,
  });
  const dateMenu = useRef<HTMLDetailsElement>(null);
  const [anchor, setAnchor] = useState("");
  const [preset, setPreset] = useState<Capture | null>(null);
  const [selectedFocus, setSelectedFocus] = useState("");
  const userId = useAuthStore((s) => s.user?.id);
  const focusKey = userId
    ? "timet-focus:" + userId + ":" + day.slice(0, 4) + "-Q" + Math.ceil(Number(day.slice(5, 7)) / 3)
    : "";
  useEffect(() => {
    try {
      setSelectedFocus(focusKey ? localStorage.getItem(focusKey) || "" : "");
    } catch {
      setSelectedFocus("");
    }
  }, [focusKey]);
  const chooseFocus = (id: string) => {
    setSelectedFocus(id);
    try {
      if (focusKey) localStorage.setItem(focusKey, id);
    } catch {
      /* This session still uses the selection. */
    }
  };
  const [refresh, setRefresh] = useState(0);
  useTimeTrackerChanges(["time", "goals", "reviews"], () => setRefresh((v) => v + 1));
  const daily = useJournal<JournalDay>(`day?day=${day}`, refresh);
  const weekly = useJournal<Preview>(`review?kind=week&anchor=${day}`, refresh);
  useEffect(() => {
    const readLocation = () => {
      const url = new URL(window.location.href);
      const wanted = url.searchParams.get("day");
      const currentDay = today();
      const selected = wanted && /^\d{4}-\d{2}-\d{2}$/.test(wanted) && wanted >= "1900-01-01" && wanted <= currentDay
        ? wanted : currentDay;
      if (wanted !== selected) {
        url.searchParams.set("day", selected);
        window.history.replaceState(null, "", url);
      }
      setDay(selected);
      const hash = url.hash.slice(1);
      setAnchor(/^entry-[a-f\d-]{36}$/i.test(hash) ? hash : "");
    };
    readLocation();
    window.addEventListener("hashchange", readLocation);
    window.addEventListener("popstate", readLocation);
    return () => {
      window.removeEventListener("hashchange", readLocation);
      window.removeEventListener("popstate", readLocation);
    };
  }, []);
  const data = daily.data,
    week = weekly.data?.report;
  useRecordAnchor(anchor, data?.day === day, !!week || weekly.error);
  const focus = data?.goals.find((g) => g.id === selectedFocus) || data?.goals[0];
  const [nowMs, setNowMs] = useState(() => Date.now());
  const entries = data?.day === day ? data.entries : undefined;
  const startMinute = data?.available_start_minute ?? 0;
  const midnight = Date.parse(day + "T00:00:00+08:00");
  const minuteOfDay = (nowMs - midnight) / 60000;
  const outsideFocusWindow = startMinute > 0 && (minuteOfDay < startMinute || minuteOfDay + 15 > 1440);
  useEffect(() => {
    const nextMidnight = midnight + 1440 * 60000;
    const viewingToday = day === today();
    const availabilityChanges = viewingToday && startMinute > 0
      ? [midnight + startMinute * 60000, nextMidnight - 15 * 60000 + 1]
      : [];
    const boundaries = viewingToday ? [...availabilityChanges, nextMidnight] : [];
    const runningToday = viewingToday && entries?.some(entry => entry.state === "running");
    for (const entry of entries ?? []) {
      if (entry.state !== "planned" || !entry.end_time) continue;
      const start = parseUtcMs(entry.start_time);
      // The focus card shows the plan when its start is less than 15 minutes away.
      boundaries.push(start - 15 * 60000 + 1, start, parseUtcMs(entry.end_time));
    }
    let lastChecked = Date.now();
    let timer: number | undefined;
    const updateClock = () => {
      window.clearTimeout(timer);
      if (document.hidden) return;
      const now = Date.now();
      const availabilityChanged = availabilityChanges.some(at => lastChecked < at && at <= now);
      lastChecked = now;
      setNowMs(now);
      if (viewingToday && now >= nextMidnight) {
        const url = new URL(window.location.href);
        if (url.searchParams.get("day") === day) {
          const nextDay = today();
          url.searchParams.set("day", nextDay);
          url.hash = "";
          window.history.replaceState(null, "", url);
          setAnchor("");
          setPreset(null);
          setDay(nextDay);
        }
        return;
      }
      if (availabilityChanged) setRefresh(value => value + 1);
      const nextMinute = runningToday ? now - now % 60_000 + 60_000 : Infinity;
      const next = boundaries.reduce((first, at) => at > now && at < first ? at : first, nextMinute);
      if (Number.isFinite(next)) timer = window.setTimeout(updateClock, Math.min(next - now, 2_147_483_647));
    };
    updateClock();
    document.addEventListener("visibilitychange", updateClock);
    window.addEventListener("focus", updateClock);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", updateClock);
      window.removeEventListener("focus", updateClock);
    };
  }, [day, midnight, startMinute, entries]);
  const running = data?.entries.find((e) => e.state === "running");
  const nextPlan = data?.entries.find(
    (e) => e.state === "planned" && e.end_time && parseUtcMs(e.end_time) > nowMs,
  );
  const untilPlan = nextPlan ? Math.floor((parseUtcMs(nextPlan.start_time) - nowMs) / 60000) : Infinity;
  const selectDay = (v: string) => {
    if (v && v >= "1900-01-01" && v <= today()) {
      if (dateMenu.current) dateMenu.current.open = false;
      setPreset(null);
      if (v === day) return;
      const url = new URL(window.location.href);
      url.searchParams.set("day", v);
      url.hash = "";
      window.history.pushState(null, "", url);
      setAnchor("");
      setDay(v);
    }
  };
  const saveDone = () => {
    setPreset(null);
    setRefresh((v) => v + 1);
  };
  const add = () => {
    const now = Math.floor((Date.now() - midnight) / 60000);
    const last = Math.min(1440, now);
    setPreset(last > startMinute
      ? { start: localInput(day, Math.max(startMinute, last - 25)), end: localInput(day, last) }
      : { start: "", end: "" });
  };
  const editEntry = (entry: Entry) => {
    if (entry.end_time) setPreset({ start: inputTime(entry.start_time), end: inputTime(entry.end_time), entry });
  };
  const mutationInFlight = useRef(false);
  const activeRead = useRef(daily.revalidate);
  useEffect(() => { activeRead.current = daily.revalidate; }, [daily.revalidate]);
  const mutateEntry = async (write: () => Promise<unknown>) => {
    if (mutationInFlight.current || daily.error)
      throw new Error(words("请先重新加载当天记录。", "Reload the day before making another change."));
    mutationInFlight.current = true;
    try {
      try {
        await write();
      } catch (error) {
        // A disconnected response may still have reached the server. Only read back.
        await activeRead.current().catch(() => {});
        const code = axios.isAxiosError(error) ? error.response?.status : undefined;
        if (code === 409) throw new Error(words("时段与已有记录或计划重叠，请修改时间后再确认。", "This interval overlaps another entry or plan. Adjust the times before confirming."));
        if (code === 404) throw new Error(words("这条记录已移除，请核对当天记录。", "This entry was removed. Check the updated day."));
        throw new Error(words("未能确认操作结果，请核对当天记录。", "The update could not be confirmed. Check the day before retrying."));
      }
      try {
        await activeRead.current();
      } catch {
        throw new Error(words("操作已保存，但当天记录未能重新读取。请点「重新加载」。", "The change was saved. Reload to see the updated day."));
      }
      weekly.reload();
    } finally {
      mutationInFlight.current = false;
    }
  };
  const planAction = async (entry: Entry, action: JournalPlanAction) => {
    if (!entry.is_plan || !entry.goal_id) throw new Error(words("请选择一条计划。", "Choose a plan."));
    if (action.type === "complete" && (!entry.end_time || parseUtcMs(entry.end_time) > Date.now()))
      throw new Error(words("请先调整为实际结束的时间。", "Set the elapsed times before confirming."));
    return mutateEntry(() => {
      if (action.type === "delete") return timelogApi.delete(entry.id);
      if (action.type === "edit")
        return timelogApi.update(entry.id, { start_time: action.start, end_time: action.end });
      return timelogApi.updateStatus(entry.id, action.type === "complete" ? "completed" : "pending");
    });
  };
  const deleteLife = (entry: Entry) =>
    mutateEntry(() => api.delete("/api/v1/journal/activities/" + entry.id));
  const refreshButton = (
    <button className="text-link" onClick={() => setRefresh((v) => v + 1)}>
      {words("重新加载", "Reload")}
    </button>
  );
  const datePicker = (
    <details className="daybook-date" ref={dateMenu}>
      <summary><CalendarDays size={16} aria-hidden="true" /><time dateTime={day}>
        {dayLabel(day, zh, { year: "numeric", month: "short", day: "numeric", weekday: "short" })}
      </time></summary>
        <div className="day-picker">
          <div className="inline-controls">
            <button aria-label={words("前一天", "Previous day")} onClick={() => selectDay(shiftDay(day, -1))}>
              <ChevronLeft size={18} />
            </button>
            <input
              aria-label={words("查看日期", "Journal date")}
              type="date"
              min="1900-01-01"
              max={today()}
              value={day}
              onChange={(e) => selectDay(e.target.value)}
            />
            <button
              aria-label={words("后一天", "Next day")}
              disabled={day >= today()}
              onClick={() => selectDay(shiftDay(day, 1))}
            >
              <ChevronRight size={18} />
            </button>
          </div>
          <button className="text-link" onClick={() => selectDay(today())}>
            {words("今天", "Today")}
          </button>
        </div>
    </details>
  );
  return (
    <div className="journal-page daybook-page">
      <header className="journal-header">
        <div>
          <h1>{words("时间手帐", "Time journal")}</h1>
        </div>
        <div className="header-actions">
          <Link className="quiet-button" href="/tracker">
            <Timer size={16} />
            {words("计时与计划", "Timer & plans")}
          </Link>
          <button className="solid-button" disabled={!data} onClick={add}>
            <Plus size={17} />
            {words("记一段时间", "Log time")}
          </button>
        </div>
      </header>
      {!data && datePicker}
      {daily.error && (
        <p role="alert">
          {words("这一天的记录加载失败。", "Could not load this day.")} {refreshButton}
        </p>
      )}
      {!data ? (
        !daily.error && <p role="status">{words("正在读取时间记录…", "Loading your day…")}</p>
      ) : (
        <>
          <div className="journal-columns">
            <MobileDayTimeline key={data.day} value={data} goals={quarterGoals} zh={zh} nowMs={nowMs} anchor={anchor} datePicker={datePicker}
              onPlanAction={planAction} onEditEntry={editEntry} onDeleteLife={deleteLife} />
            <div className="side-stack">
              {day === today() && <NextDeliverable zh={zh} revision={refresh} />}
              <section className="paper pace-card">
                <h2>
                  <BookOpen size={19} />
                  {words("这一周的节奏", "Week in view")}
                </h2>
                {week ? (
                  <>
                    <p>
                      <strong>{duration(week.minutes, zh)}</strong>
                      <span>
                        {" "}
                        · {week.days} {words("个记录日", "days recorded")}
                      </span>
                    </p>
                    <div className="spark-week">
                      {week.trend.map((b) => (
                        <button
                          key={b.date}
                          onClick={() => selectDay(b.date)}
                          disabled={b.date > today()}
                          aria-pressed={b.date === day}
                          title={b.date + " · " + duration(b.minutes, zh)}
                          aria-label={b.date + " · " + duration(b.minutes, zh)}
                        >
                          <span className="spark-track">
                            <i
                              style={{
                                height: b.minutes
                                  ? Math.max(
                                      5,
                                      (b.minutes / Math.max(1, ...week.trend.map((t) => t.minutes))) * 100,
                                    ) + "%"
                                  : 0,
                              }}
                            />
                          </span>
                          <small>{dayLabel(b.date, zh, { weekday: "narrow" })}</small>
                        </button>
                      ))}
                    </div>
                    <Link className="text-link" href={`/reviews?kind=week&date=${day}`}>
                      {words("打开本周复盘", "Open weekly review")} <ArrowRight size={14} />
                    </Link>
                  </>
                ) : (
                  <p>{weekly.error ? refreshButton : words("正在读取…", "Loading…")}</p>
                )}
              </section>
            </div>
          </div>
          <div className="journal-columns second-row">
            <section className="paper">
              <h2><Clock3 size={19} />{words("当天时间分配", "Daily time allocation")}</h2>
              <p className="mt-2">{words("目标投入", "Goal time")} {duration(data.goal_minutes, zh)} · {words("生活时间", "Everyday time")} {duration(data.life_minutes, zh)}</p>
              <p className="muted">{words("每日可用时段", "Daily planning window")} {clockMinute(startMinute)}–24:00 · {duration(1440 - startMinute, zh)}</p>
              <details className="gap-list">
                <summary>
                  {words("查看可补记时段", "Show available intervals")} · {data.gaps.length}
                </summary>
                <p>
                  {words(
                    "只补记你记得的部分，空白也可以保留。",
                    "Record the parts you remember. Open time can stay open.",
                  )}
                </p>
                {data.gaps.map((g) => (
                  <button
                    key={g.start_minute}
                    onClick={() =>
                      setPreset({
                        start: localInput(day, g.start_minute),
                        end: localInput(day, g.end_minute),
                      })
                    }
                  >
                    <Plus size={13} /> {clockMinute(g.start_minute)}–{clockMinute(g.end_minute)}
                  </button>
                ))}
              </details>
            </section>
            <aside className="side-stack">
              {day === today() && (
                <section className="paper focus-card">
                  <h2>
                    <Compass size={19} />
                    {words("下一小步", "Next small step")}
                  </h2>
                  {running ? (
                    <>
                      <p>
                        {words("正在计时", "Timer running")} · <strong>{running.title}</strong>
                      </p>
                      <Link className="text-link" href="/tracker">
                        {words("回到当前计时", "Return to timer")} <ArrowRight size={14} />
                      </Link>
                    </>
                  ) : nextPlan && untilPlan < 15 ? (
                    <>
                      <p>
                        {words("这段时间已有安排", "You have a plan in this time")} ·{" "}
                        <strong>{nextPlan.note || nextPlan.title}</strong>
                      </p>
                      <p>
                        {inputTime(nextPlan.start_time).slice(11)}–{inputTime(nextPlan.end_time!).slice(11)}
                      </p>
                      <Link className="text-link" href="/tracker">
                        {words("查看计划", "View plan")} <ArrowRight size={14} />
                      </Link>
                    </>
                  ) : outsideFocusWindow ? (
                    <p>
                      {minuteOfDay < startMinute
                        ? words("今天的可用时段从 ", "Today's planning window opens at ") + clockMinute(startMinute) + (zh ? " 开始。" : ".")
                        : words("今天的可用时段即将结束。", "Today's planning window is almost over.")}
                    </p>
                  ) : focus ? (
                    <>
                      <label className="sr-only" htmlFor="focus-goal">
                        {words("选择关注目标", "Choose focus goal")}
                      </label>
                      <select id="focus-goal" value={focus.id} onChange={(e) => chooseFocus(e.target.value)}>
                        {data.goals.map((g) => (
                          <option key={g.id} value={g.id}>
                            {g.title}
                          </option>
                        ))}
                      </select>
                      {selectedFocus && (
                        <button className="text-link" onClick={() => chooseFocus("")}>
                          {words("恢复系统推荐", "Use suggested goal")}
                        </button>
                      )}
                      <p>
                        {words("近七天", "Last seven days")} {duration(focus.recent_minutes, zh)} ·{" "}
                        {focus.recent_days} {words("个记录日", "active days")}
                      </p>
                      {focus.target_hours > 0 && (
                        <>
                          <div className="thin-rail">
                            <i
                              style={{
                                width: Math.min(100, (focus.logged_hours / focus.target_hours) * 100) + "%",
                              }}
                            />
                          </div>
                          <small>
                            {words("季度投入", "Quarter time")} {focus.logged_hours} / {focus.target_hours} h
                          </small>
                        </>
                      )}
                      <p>
                        {words(
                          "结合季度预算和近七天的记录，选一段 15 分钟的小任务就可以开始。",
                          "Choose a 15-minute task using your quarter budget and recent activity.",
                        )}
                      </p>
                      <Link className="text-link" href={`/tracker?goal=${focus.id}`}>
                        {words("用这个目标计时", "Use this goal in timer")} <ArrowRight size={14} />
                      </Link>
                    </>
                  ) : (
                    <Link className="text-link" href="/goals">
                      {words("选择一个季度目标", "Set a quarterly goal")} <ArrowRight size={14} />
                    </Link>
                  )}
                </section>
              )}
              <section className="paper reward-link">
                <Coffee size={21} />
                <div>
                  <h2>{words("我的完成奖励", "My goal rewards")}</h2>
                  <Link className="text-link" href="/goals#rewards">
                    {words("查看奖励与成果", "View rewards and outcomes")} <Gift size={14} />
                  </Link>
                </div>
              </section>
            </aside>
          </div>
        </>
      )}
      {preset && data && (
        <CaptureDialog preset={preset} day={data} saved={saveDone} close={() => setPreset(null)} />
      )}
    </div>
  );
}

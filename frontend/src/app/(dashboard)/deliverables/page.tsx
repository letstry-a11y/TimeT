"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowRight, CalendarDays, CheckCircle2, ChevronLeft, ChevronRight, Circle, Flag, ListChecks, Repeat2, X } from "lucide-react";
import { useTranslation } from "@/i18n";
import { dayLabel, shiftDay, today, useApiRead } from "@/lib/journal";
import { Deliverable, DeliverableDetail, DeliveryPeriod, GoalPeriod, byDeadline, dueLabel, isDay, isOpen, itemLink, localMoment, movePeriod, periodLink, periodStart, statusText } from "@/lib/deliverables";
import "./deliverables.css";

type Words = (cn: string, en: string) => string;

function quarterLink(item: Deliverable) {
  return "/goals?year=" + item.goal_year + "&quarter=" + item.goal_quarter + "#goal-" + item.goal_id;
}

function GoalRow({ item, href, zh }: { item: Deliverable; href: string; zh: boolean }) {
  return (
    <a className="delivery-row" href={href}>
      {item.status === "done" ? <CheckCircle2 size={18} /> : <Circle size={16} />}
      <span className="delivery-row-main">
        <strong>{item.title}</strong>
        <small>{item.parent_title || item.goal_title}</small>
        {item.next_step && isOpen(item) && <span>{zh ? "下一步 · " : "Next · "}{item.next_step}</span>}
      </span>
      <span className="delivery-row-end">
        <b>{dueLabel(item, zh)}</b>
        <small>{statusText(item.status, zh)}</small>
      </span>
      <ChevronRight size={15} />
    </a>
  );
}

function Followup({ item, zh }: { item: Deliverable; zh: boolean }) {
  if (item.followup_paused || item.followup_state === "paused") return <>{zh ? "已暂停跟进" : "Follow-up paused"}</>;
  if (item.followup_state === "sent") return <>{zh ? "已询问，待回复" : "Check-in sent, awaiting reply"}</>;
  if (item.next_followup_at) return <>{localMoment(item.next_followup_at, zh)}{item.followup_state === "pending" && (zh ? " · 提醒待设置" : " · scheduling pending")}</>;
  return <>{zh ? "尚未约定" : "Not scheduled"}</>;
}

function History({ item, zh, w }: { item: DeliverableDetail; zh: boolean; w: Words }) {
  const display = (value: unknown) => {
    if (typeof value !== "string") return w("未设置", "Not set");
    return isDay(value) ? dayLabel(value, zh, { year: "numeric", month: "long", day: "numeric" }) : localMoment(value, zh);
  };
  // Replay backwards so date-only changes keep the time precision that applied at that point.
  let day: unknown = item.due_date;
  let time: unknown = item.due_at;
  const dates = item.history.slice().reverse().flatMap(event => {
    const { due_date, due_at } = event.changes;
    if (!due_date && !due_at) return [];
    const after = display(time ?? day);
    if (due_date) day = due_date.before;
    if (due_at) time = due_at.before;
    return [{ at: event.at, before: display(time ?? day), after }];
  });
  if (!dates.length) return null;
  return (
    <details className="delivery-history">
      <summary>{w("交期变更", "Deadline changes")} ({dates.length})</summary>
      <ul>{dates.map((change, i) => <li key={change.at + i}>{change.before} → {change.after}<small>{localMoment(change.at, zh)}</small></li>)}</ul>
    </details>
  );
}

function Detail({ item, zh, w, back }: { item: DeliverableDetail; zh: boolean; w: Words; back: string }) {
  return (
    <article className="paper delivery-detail" id={"task-" + item.id} tabIndex={-1}>
      <div className="delivery-detail-top">
        <span className="delivery-kind"><Flag size={15} />{item.kind === "week" ? w("周目标", "Weekly goal") : w("月目标", "Monthly goal")} · {statusText(item.status, zh)}</span>
        <a className="text-link" aria-label={w("收起目标详情", "Close goal details")} href={back}><X size={18} /></a>
      </div>
      <h2>{item.title}</h2>
      <p className="delivery-deadline">{dueLabel(item, zh)}</p>
      <dl className="delivery-facts">
        <dt>{w("季度目标", "Quarterly goal")}</dt><dd><Link href={quarterLink(item)}>{item.goal_year} Q{item.goal_quarter} · {item.goal_title}</Link></dd>
        {item.parent_id && <><dt>{w("月目标", "Monthly goal")}</dt><dd><a href={"#task-" + item.parent_id}>{item.parent_title}</a></dd></>}
        <dt>{w("完成条件", "Done when")}</dt><dd>{item.acceptance}</dd>
        {item.progress_note && <><dt>{w("最新进展", "Latest update")}</dt><dd>{item.progress_note}</dd></>}
        {item.blocker && <><dt>{w("待解决", "Blocker")}</dt><dd>{item.blocker}</dd></>}
        {isOpen(item) && <><dt>{w("下一步", "Next step")}</dt><dd>{item.next_step || w("待商定", "To be agreed")}</dd><dt>{w("Agent 跟进", "Agent check-in")}</dt><dd><Followup item={item} zh={zh} /></dd></>}
        {item.status === "done" && item.completed_at && <><dt>{w("确认完成", "Completed")}</dt><dd>{localMoment(item.completed_at, zh)}</dd></>}
      </dl>
      {!!item.children.length && <section className="delivery-milestones"><h3>{w("各周进展", "Weekly milestones")}</h3>{item.children.slice().sort(byDeadline).map(child => <GoalRow key={child.id} item={child} href={itemLink(child)} zh={zh} />)}</section>}
      <History item={item} zh={zh} w={w} />
    </article>
  );
}

function Feedback({ error, retry, w }: { error: boolean; retry: () => void; w: Words }) {
  return error
    ? <p role="alert" className="delivery-feedback">{w("目标暂时无法读取。", "Could not load goals.")} <button className="text-link" onClick={retry}>{w("重试", "Retry")}</button></p>
    : <p role="status" className="delivery-feedback">{w("正在读取目标…", "Loading goals…")}</p>;
}

function Board() {
  const { isZh: zh } = useTranslation();
  const w: Words = (cn, en) => zh ? cn : en;
  const query = useSearchParams();
  const kind: GoalPeriod = query.get("kind") === "month" ? "month" : "week";
  const requested = query.get("date");
  const anchor = isDay(requested) ? requested : today();
  const start = periodStart(kind, anchor);
  const base = periodLink(kind, anchor);
  const [selected, setSelected] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const sync = () => setSelected(/^#task-([\da-f]{8}-[\da-f-]{27})$/i.exec(window.location.hash)?.[1] || "");
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, [base]);
  useEffect(() => {
    const refresh = () => setRevision(value => value + 1);
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, []);
  const period = useApiRead<DeliveryPeriod>("/api/v1/deliverables?kind=" + kind + "&date=" + start, revision);
  const detail = useApiRead<DeliverableDetail>(selected ? "/api/v1/deliverables/" + selected : null, revision);
  useEffect(() => {
    if (selected && detail.data?.id === selected) document.getElementById("task-" + selected)?.focus({ preventScroll: false });
  }, [selected, detail.data?.id]);
  const data = period.data;
  const items = (data?.items || []).slice().sort(byDeadline);
  const open = items.filter(isOpen);
  const closed = items.filter(item => !isOpen(item));
  const first = open[0];
  const formatMonth = { year: "numeric", month: "long" } as const;
  const label = kind === "month" ? dayLabel(start, zh, formatMonth)
    : dayLabel(start, zh, { year: "numeric", month: "short", day: "numeric" }) + " – " + dayLabel(shiftDay(start, 6), zh, { month: "short", day: "numeric" });
  const unit = kind === "week" ? w("周", "Week") : w("月", "Month");
  return (
    <div className="journal-page delivery-board">
      <header className="journal-header">
        <div><p className="context-line"><Flag size={15} />{w("目标管理", "Goals")}</p><h1>{w("周与月目标", "Weekly & monthly goals")}</h1></div>
        <Link className="quiet-button" href="/goals">{w("季度目标", "Quarterly goals")}<ArrowRight size={15} /></Link>
      </header>
      <nav className="delivery-controls" aria-label={w("周期选择", "Period navigation")}>
        <div className="delivery-tabs">
          {(["week", "month"] as const).map(key => <Link aria-current={key === kind ? "page" : undefined} key={key} href={periodLink(key, anchor)}>{key === "week" ? w("周目标", "Weekly") : w("月目标", "Monthly")}</Link>)}
        </div>
        <div className="delivery-range">
          <Link aria-label={w("上一" + unit, "Previous " + kind)} href={periodLink(kind, movePeriod(kind, start, -1))}><ChevronLeft size={18} /></Link>
          <strong>{label}</strong>
          <Link aria-label={w("下一" + unit, "Next " + kind)} href={periodLink(kind, movePeriod(kind, start, 1))}><ChevronRight size={18} /></Link>
          <Link className="text-link" href={periodLink(kind, today())}>{kind === "week" ? w("本周", "This week") : w("本月", "This month")}</Link>
        </div>
      </nav>
      {selected && (detail.data ? <Detail item={detail.data} zh={zh} w={w} back={base} /> : <Feedback error={detail.error} retry={detail.reload} w={w} />)}
      {period.error && <Feedback error retry={period.reload} w={w} />}
      {!data && !period.error && <Feedback error={false} retry={period.reload} w={w} />}
      {data && <div className="delivery-layout">
        <div className="delivery-stack">
          <section className="paper delivery-focus">
            <h2><CalendarDays size={19} />{w("最近要交", "Next delivery")}</h2>
            {first ? <>
              <a className="delivery-focus-title" href={base + "#task-" + first.id}>{first.title}<ArrowRight size={19} /></a>
              <p className="delivery-deadline">{dueLabel(first, zh)}</p>
              <dl className="delivery-facts">
                <dt>{w("完成条件", "Done when")}</dt><dd>{first.acceptance}</dd>
                {first.next_step && <><dt>{w("下一步", "Next step")}</dt><dd>{first.next_step}</dd></>}
                <dt>{w("季度目标", "Quarterly goal")}</dt><dd><Link href={quarterLink(first)}>{first.goal_title}</Link></dd>
              </dl>
            </> : <p className="delivery-empty">{items.length ? w("这段时间的交付已处理。", "All deliveries in this period have been resolved.") : (kind === "week" ? w("这周还没有安排交付。", "No deliveries planned for this week.") : w("这个月还没有安排交付。", "No deliveries planned for this month."))}</p>}
            {!items.length && <p className="muted">{w("可以在聊天里说「这周五交初稿」，并告诉 Agent 它属于哪个季度目标。", "Tell your agent what is due and which quarterly goal it supports.")}</p>}
          </section>
          {open.length > 1 && <section className="paper"><h2><ListChecks size={18}/>{kind === "week" ? w("其他周内安排", "Also this week") : w("其他月内安排", "Also this month")}</h2>{open.slice(1).map(item => <GoalRow key={item.id} item={item} zh={zh} href={base + "#task-" + item.id} />)}</section>}
          {!!closed.length && <details className="paper delivery-closed"><summary>{w("已完成及取消的目标", "Completed & cancelled")} ({closed.length})</summary>{closed.map(item => <GoalRow key={item.id} item={item} zh={zh} href={base + "#task-" + item.id} />)}</details>}
        </div>
        <section className="paper delivery-habits">
          <h2><Repeat2 size={19} />{w("习惯节奏", "Habits")}</h2>
          {!data.habits.length && <p className="muted">{w("这个周期还没有约定习惯频率。", "No habit cadence has been set for this period.")}</p>}
          {data.habits.map(habit => {
            const suffix = habit.unit === "days" ? w("天", "days") : w("次", "sessions");
            return <div className="delivery-habit" key={habit.goal_id}>
              <strong>{habit.goal_title}</strong>
              <div><span>{habit.actual} {suffix}</span><small>{w("每周约定", "Weekly target")} {habit.frequency} {suffix}</small></div>
              {kind === "week" && <progress aria-label={habit.goal_title} value={Math.min(habit.actual, habit.frequency)} max={habit.frequency} />}
            </div>;
          })}
        </section>
      </div>}
    </div>
  );
}

export default function DeliverablesPage() {
  return <Suspense><Board /></Suspense>;
}

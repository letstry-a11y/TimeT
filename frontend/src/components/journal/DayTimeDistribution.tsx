"use client";

import type { CSSProperties } from "react";
import { clockMinute, type Entry } from "@/lib/journal";
import { parseUtcMs } from "@/lib/utils";
import styles from "./DayTimeDistribution.module.css";

interface Props {
  rows: Array<{ entry: Entry; label: string; start: number; end: number }>;
  day: string;
  nowMs: number;
  availableStartMinute: number;
  zh: boolean;
  onSelect: (id: string) => void;
  colorFor: (id: string) => CSSProperties;
}

interface Interval {
  id: string;
  label: string;
  start: number;
  end: number;
}

const dayMinutes = 1440;
const clip = (minute: number) => Math.max(0, Math.min(dayMinutes, minute));
const railPosition = (minute: number) => (minute / dayMinutes * 100) + "cqw";

/** Overlaps stay on the same time scale, in separate, independently tappable lanes. */
function splitLanes(intervals: Interval[]): Interval[][] {
  const lanes: Interval[][] = [[]];
  intervals.sort((a, b) => a.start - b.start || a.end - b.end);
  for (const item of intervals) {
    const free = lanes.find(lane => !lane.length || lane[lane.length - 1].end <= item.start);
    if (free) free.push(item);
    else lanes.push([item]);
  }
  return lanes;
}

export default function DayTimeDistribution({ rows, day, nowMs, availableStartMinute, zh, onSelect, colorFor }: Props) {
  const midnight = Date.parse(day + "T00:00:00+08:00");
  const minute = (stamp: number) => clip((stamp - midnight) / 60_000);
  const elapsed = minute(nowMs);
  const actual: Interval[] = [];
  const plans: Interval[] = [];
  for (const { entry, label, start, end } of rows) {
    if (entry.state === "skipped") continue;
    const goal = entry.goal_id ? entry.title.trim() : "";
    const description = goal && goal !== label ? goal + " · " + label : label;
    const add = (to: Interval[], from: number, until: number) => {
      const a = clip(from), b = clip(until);
      if (b > a) to.push({ id: entry.id, label: description, start: a, end: b });
    };
    if (entry.state === "running" || (entry.state === "actual" && entry.end_time)) {
      add(actual, start, entry.state === "running" ? elapsed : Math.min(end, elapsed));
    }
    if (entry.is_plan) {
      if (entry.state === "planned" && entry.end_time) add(plans, start, end);
      else if (entry.state === "actual" && entry.original_start_time && entry.original_end_time) {
        add(plans, minute(parseUtcMs(entry.original_start_time)), minute(parseUtcMs(entry.original_end_time)));
      }
    }
  }
  const tracks = [
    { key: "actual", label: zh ? "实际" : "Actual", lanes: splitLanes(actual) },
    { key: "plan", label: zh ? "计划" : "Plans", lanes: splitLanes(plans) },
  ];
  const quietEnd = clip(availableStartMinute);
  return <figure className={styles.figure} aria-label={zh ? "全天时间分布" : "Daily time distribution"}>
    <figcaption className={styles.title}>{zh ? "时间分布" : "Time distribution"}</figcaption>
    {tracks.map(track => <div key={track.key} className={styles.row} data-track={track.key}>
      <span className={styles.label}>{track.label}</span>
      <div className={styles.stack}>
        {track.lanes.map((lane, laneIndex) => <div className={styles.lane} key={laneIndex}>
          <div className={styles.rail} aria-hidden="true">
            {quietEnd > 0 && <i className={styles.quiet} style={{ width: quietEnd / dayMinutes * 100 + "%" }} />}
          </div>
          {lane.map(({ id, label, start, end }, i) => {
            // Give a short mark the surrounding free space, up to a 44px target.
            // Midpoints of the gaps bound each target so adjacent buttons never overlap.
            const lower = i ? (lane[i - 1].end + start) / 2 : 0;
            const upper = i + 1 < lane.length ? (end + lane[i + 1].start) / 2 : dayMinutes;
            const style = {
              ...colorFor(id),
              "--from": railPosition(start), "--to": railPosition(end),
              "--middle": railPosition((start + end) / 2),
              "--lower": railPosition(lower), "--upper": railPosition(upper),
            } as CSSProperties;
            const description = track.label + " · " + label + " · " +
              clockMinute(Math.floor(start)) + "–" + clockMinute(Math.floor(end));
            return <button key={id} type="button" data-entry-id={id} aria-controls={`entry-${id}`} className={styles.hit}
              style={style} title={description} aria-label={description} onClick={() => onSelect(id)}>
              <span className={styles.mark} aria-hidden="true" />
            </button>;
          })}
        </div>)}
      </div>
    </div>)}
    <div className={styles.axisRow} aria-hidden="true">
      <div className={styles.axis}>{[0,6,12,18,24].map(hour =>
        <span key={hour} style={{left: hour / 24 * 100 + "%"}}>{String(hour).padStart(2,"0")}<small>:00</small></span>
      )}</div>
    </div>
    {quietEnd > 0 && quietEnd < dayMinutes && <p className={styles.window}>
      {zh ? "每日可用时段 " : "Daily planning window "}{clockMinute(Math.floor(quietEnd))}–24:00
    </p>}
  </figure>;
}

import { WeeklyReport } from "@/types";

export function WeekBars({ days, locale }: { days: WeeklyReport["daily_breakdown"]; locale: string }) {
  const peak = Math.max(1, ...days.map(day => day.hours));
  const label = new Intl.DateTimeFormat(locale, { weekday: "short", month: "numeric", day: "numeric", timeZone: "UTC" });
  return (
    <ul className="week-bars">
      {days.map(day => (
        <li key={day.date}>
          <time dateTime={day.date}>{label.format(new Date(day.date + "T00:00:00Z"))}</time>
          <div className="thin-rail" aria-hidden="true"><i style={{ width: day.hours / peak * 100 + "%" }} /></div>
          <strong>{day.hours.toFixed(1)}h</strong>
        </li>
      ))}
    </ul>
  );
}

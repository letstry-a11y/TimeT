import type { CSSProperties } from "react";
import type { Entry, Life } from "@/lib/journal";
import type { Goal } from "@/types";

type ColorGoal = Pick<Goal, "id" | "color" | "created_at">;
const lifeHues: Record<Life, number> = { rest: 40, travel: 265, daily: 205, other: 330 };
const minSeparation = 24;

/** Keep the configured hue while leaving saturation and contrast to the active theme. */
function hexHue(color?: string): number | undefined {
  const hex = color?.trim().match(/^#?([\da-f]{3}|[\da-f]{6})$/i)?.[1];
  if (!hex) return;
  const full = hex.length === 3 ? Array.from(hex, digit => digit + digit).join("") : hex;
  const [r, g, b] = [0, 2, 4].map(offset => parseInt(full.slice(offset, offset + 2), 16));
  const high = Math.max(r, g, b), chroma = high - Math.min(r, g, b);
  if (!chroma) return;
  let sector: number;
  if (high === r) sector = (g - b) / chroma;
  else if (high === g) sector = 2 + (b - r) / chroma;
  else sector = 4 + (r - g) / chroma;
  return (sector * 60 + 360) % 360;
}

function distance(a: number, b: number) {
  const gap = Math.abs(a - b);
  return Math.min(gap, 360 - gap);
}

function idHue(id: string) {
  let hash = 2166136261;
  for (let i = 0; i < id.length; i++) hash = Math.imul(hash ^ id.charCodeAt(i), 16777619);
  return (hash >>> 0) % 360;
}

function availableHue(occupied: number[], preferred: number) {
  if (occupied.every(hue => distance(hue, preferred) >= minSeparation)) return preferred;
  // The midpoint of the largest unused arc has the best separation from its neighbours.
  const ordered = [...occupied].sort((a, b) => a - b);
  let widest = -1, choice = preferred;
  for (let i = 0; i < ordered.length; i++) {
    const next = i + 1 < ordered.length ? ordered[i + 1] : ordered[0] + 360;
    const width = next - ordered[i], middle = (ordered[i] + width / 2) % 360;
    if (width > widest || (width === widest && distance(preferred, middle) < distance(preferred, choice))) {
      widest = width;
      choice = middle;
    }
  }
  return choice;
}

function goalKey(entry: Entry) {
  return entry.goal_id || (entry.category === "goal" ? "untagged:" + entry.title : undefined);
}

export function journalEntryColors(entries: Entry[], goals: ColorGoal[]): Map<string, CSSProperties> {
  const catalog = [...goals].sort((a, b) => (a.created_at || "").localeCompare(b.created_at || "") || a.id.localeCompare(b.id));
  const goalHues = new Map<string, number>();
  const occupied: number[] = [];
  // Reserve distinct explicit choices before allocating any defaults, even for goals with no entries today.
  for (const goal of catalog) {
    const hue = hexHue(goal.color);
    if (hue !== undefined && occupied.every(other => distance(hue, other) >= minSeparation)) {
      goalHues.set(goal.id, hue);
      occupied.push(hue);
    }
  }
  occupied.push(...Object.values(lifeHues));
  function assign(id: string) {
    if (goalHues.has(id)) return;
    const hue = availableHue(occupied, idHue(id));
    goalHues.set(id, hue);
    occupied.push(hue);
  }
  for (const goal of catalog) assign(goal.id);
  // Historical entries can refer to a goal outside the selected catalog.
  const referenced = new Set(entries.map(goalKey).filter((id): id is string => id !== undefined));
  for (const id of [...referenced].sort()) assign(id);

  const colors = new Map<string, CSSProperties>();
  for (const entry of entries) {
    const key = goalKey(entry);
    const hue = key === undefined ? lifeHues[entry.category as Life] : goalHues.get(key)!;
    colors.set(entry.id, {
      "--entry-color": `hsl(${hue} var(--entry-ink))`,
      "--entry-tint": `hsl(${hue} var(--entry-surface))`,
    } as CSSProperties);
  }
  return colors;
}

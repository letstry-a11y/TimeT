"use client";

import Link from "next/link";
import { ArrowRight, Flag } from "lucide-react";
import { useApiRead } from "@/lib/journal";
import { Deliverable, dueLabel, itemLink } from "@/lib/deliverables";

export default function NextDeliverable({ zh, revision }: { zh: boolean; revision: number }) {
  const { data, error, reload } = useApiRead<Deliverable | null>("/api/v1/deliverables/upcoming", revision);
  return (
    <section className="paper flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0 break-words">
        <h2><Flag size={18} />{zh ? "最近要交" : "Next delivery"}</h2>
        {data && <Link href={itemLink(data)} className="text-link mt-2">{data.title} · {dueLabel(data, zh)}<ArrowRight size={14} /></Link>}
        {data === null && !error && <p className="muted mt-1">{zh ? "还没有待交付的目标。" : "No open deliveries."}</p>}
        {error && <button className="text-link mt-1" onClick={reload}>{zh ? "读取失败，重新加载" : "Could not load · Retry"}</button>}
      </div>
      <Link className="quiet-button" href="/deliverables">{zh ? "周与月目标" : "Weekly & monthly goals"}<ArrowRight size={15} /></Link>
    </section>
  );
}

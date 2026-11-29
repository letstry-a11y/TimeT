"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Deliverable, itemLink, statusText } from "@/lib/deliverables";
import { useApiRead } from "@/lib/journal";

export default function QuarterDeliverables({ goalId, zh }: { goalId: string; zh: boolean }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (window.location.hash === "#goal-" + goalId) setOpen(true);
  }, [goalId]);
  const { data, error, reload } = useApiRead<Deliverable[]>(open ? "/api/v1/deliverables/quarter/" + goalId : null);
  return (
    <details className="mt-3 border-t border-gray-100 pt-2 text-sm" open={open} onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">{zh ? "周与月交付成果" : "Weekly & monthly deliveries"}</summary>
      {open && <>
        {error && <button className="text-link mt-2" onClick={reload}>{zh ? "读取失败，重试" : "Could not load · Retry"}</button>}
        {!data && !error && <p className="muted mt-2">{zh ? "正在读取…" : "Loading…"}</p>}
        {data?.length === 0 && <p className="muted mt-2">{zh ? "这个季度目标还没有关联交付。" : "No deliveries linked to this goal."}</p>}
        <ul>{data?.map(item => <li key={item.id} className="mt-2 flex items-baseline justify-between gap-2">
          <Link href={itemLink(item)} className="text-link">{item.title}</Link><span className="muted shrink-0">{statusText(item.status, zh)}</span>
        </li>)}</ul>
      </>}
    </details>
  );
}

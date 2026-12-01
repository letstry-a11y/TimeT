"use client";

import { useEffect, useRef } from "react";

export function useRecordAnchor(anchor: string, dataReady: boolean, headerReady = true) {
  const recheck = useRef<(() => void) | null>(null);

  useEffect(() => {
    if (!anchor) return;
    let frame = 0;
    const events = new AbortController();
    const viewport = window.visualViewport;
    const reveal = () => {
      frame = 0;
      const row = document.getElementById(anchor);
      if (!row || window.location.hash !== "#" + anchor) return;
      const box = row.getBoundingClientRect();
      const tabs = document.querySelector(".mobile-tabs")?.getBoundingClientRect();
      const viewportTop = viewport?.offsetTop ?? 0;
      const viewportBottom = viewportTop + (viewport?.height ?? window.innerHeight);
      const top = viewportTop + 8;
      const bottom = Math.min(viewportBottom, tabs?.height ? tabs.top : Infinity) - 8;
      const space = bottom - top;
      if (space <= 0 || (box.top >= top - 1 && box.bottom <= bottom + 1)) return;
      // Center a normal row above the fixed tabs. A long record starts at its first line.
      const delta = box.top - top - Math.max(0, (space - box.height) / 2);
      if (Math.abs(delta) > 1) window.scrollBy({ top: delta, behavior: "instant" });
    };
    const schedule = () => {
      if (!events.signal.aborted && !frame) frame = requestAnimationFrame(reveal);
    };
    recheck.current = schedule;
    // The week chart and today's delivery card can resize after the target row appears.
    const layout = new ResizeObserver(schedule);
    const page = document.querySelector(".app-content");
    if (page) layout.observe(page);
    const stop = () => {
      recheck.current = null;
      events.abort();
      layout.disconnect();
      cancelAnimationFrame(frame);
    };
    const options = { signal: events.signal, passive: true, capture: true };
    for (const event of ["wheel", "touchmove", "pointerdown"]) window.addEventListener(event, stop, options);
    window.addEventListener("keydown", (event) => {
      if (["Tab", " ", "PageUp", "PageDown", "Home", "End", "ArrowUp", "ArrowDown"].includes(event.key)) stop();
    }, options);
    viewport?.addEventListener("resize", schedule, options);
    schedule();
    return stop;
  }, [anchor]);

  useEffect(() => { recheck.current?.(); }, [dataReady, headerReady]);
}

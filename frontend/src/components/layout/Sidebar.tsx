"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import {
  BarChart3,
  BookMarked,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  Clock,
  Compass,
  Flag,
  ListChecks,
  LogOut,
  MessagesSquare,
  Network,
  Menu,
  PanelsTopLeft,
  X,
} from "lucide-react";
import { LanguageSwitcher } from "@/components/LanguageSwitcher";
import { useTranslation } from "@/i18n";
import { useAuthStore } from "@/store/auth";

const pages = [
  { path: "/conversation", shortZh: "对话", shortEn: "Chat", icon: MessagesSquare, zh: "记录对话", en: "Conversation" },
  { path: "/knowledge", shortZh: "知识", shortEn: "Library", icon: Network, zh: "知识树与书架", en: "Knowledge library" },
  { path: "/dashboard", shortZh: "今日", shortEn: "Journal", icon: CalendarDays, zh: "时间手帐", en: "Time journal" },
  { path: "/tracker", icon: Clock, zh: "计时与计划", en: "Timer & plans" },
  { path: "/deliverables", shortZh: "目标", shortEn: "Goals", icon: ListChecks, zh: "周与月目标", en: "Weekly & monthly goals" },
  { path: "/goals", icon: Flag, zh: "目标与奖励", en: "Goals & rewards" },
  { path: "/reviews", icon: BookMarked, zh: "周期复盘", en: "Periodic reviews" },
  { path: "/visions", icon: Compass, zh: "我的愿景", en: "Visions" },
  { path: "/overview", icon: PanelsTopLeft, zh: "目标概览", en: "Goal overview" },
  { path: "/reports", icon: BarChart3, zh: "数据报表", en: "Reports" },
];

export function Sidebar() {
  const path = usePathname();
  const { isZh: zh, t } = useTranslation();
  const { user, logout } = useAuthStore();
  const [small, setSmall] = useState(false);
  const [open, setOpen] = useState(false);
  const [theme, setTheme] = useState("system");
  const themeRef = useRef("system");
  useEffect(() => {
    let stored = "system";
    try { stored = localStorage.getItem("timet:theme") || "system"; } catch {}
    if (!["system", "light", "dark"].includes(stored)) stored = "system";
    themeRef.current = stored;
    setTheme(stored);
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      let choice = themeRef.current;
      try { choice = localStorage.getItem("timet:theme") || "system"; } catch {}
      if (!["system", "light", "dark"].includes(choice)) choice = "system";
      themeRef.current = choice;
      setTheme(choice);
      document.documentElement.dataset.theme = choice;
    };
    media.addEventListener("change", apply);
    window.addEventListener("storage", apply);
    apply();
    return () => { media.removeEventListener("change", apply); window.removeEventListener("storage", apply); };
  }, []);
  const chooseTheme = (choice: string) => {
    themeRef.current = choice;
    setTheme(choice);
    try { localStorage.setItem("timet:theme", choice); } catch {}
    document.documentElement.dataset.theme = choice;
  };
  return (
    <>
    <aside className={["journal-sidebar", small ? "narrow" : "", open ? "mobile-open" : ""].join(" ")}>
      <div className="brand-row">
        <Link href="/conversation" className="brand" title="TimeTracker" onClick={() => setOpen(false)}>
          <span>
            <Clock size={21} strokeWidth={2.25} />
          </span>
          <b>TimeTracker</b>
        </Link>
        <button
          className="desktop-toggle"
          onClick={() => setSmall(!small)}
          aria-label={zh ? "切换导航宽度" : "Toggle navigation width"}
        >
          {small ? <ChevronRight size={15} /> : <ChevronLeft size={15} />}
        </button>
        <button
          className="mobile-toggle"
          onClick={() => setOpen(!open)}
          aria-controls="primary-menu"
          aria-expanded={open}
          aria-label={zh ? "导航菜单" : "Navigation menu"}
        >
          {open ? <X size={22} /> : <Menu size={22} />}
        </button>
      </div>
      <nav id="primary-menu" aria-label={zh ? "主导航" : "Main navigation"}>
        {pages.map((p) => (
          <Link
            href={p.path}
            key={p.path}
            title={zh ? p.zh : p.en}
            aria-current={path === p.path ? "page" : undefined}
            onClick={() => setOpen(false)}
          >
            <p.icon size={19} />
            <span>{zh ? p.zh : p.en}</span>
          </Link>
        ))}
      </nav>
      <div className="sidebar-bottom">
        <div className="account-name">{user?.username}</div>
        <label className="theme-selector">
          <span>{zh ? "外观" : "Appearance"}</span>
          <select value={theme} onChange={event => chooseTheme(event.target.value)} aria-label={zh ? "界面外观" : "Appearance"}>
            <option value="system">{zh ? "跟随系统" : "System"}</option>
            <option value="light">{zh ? "明色" : "Light"}</option>
            <option value="dark">{zh ? "暗色" : "Dark"}</option>
          </select>
        </label>
        <LanguageSwitcher collapsed={small} />
        <button
          className="logout"
          title={t("nav.logout")}
          aria-label={t("nav.logout")}
          onClick={() => {
            try {
              const prefix = "timet-chat:" + user?.id + ":";
              Object.keys(sessionStorage).filter((key) => key.startsWith(prefix)).forEach((key) => sessionStorage.removeItem(key));
            } catch { /* Storage may be disabled. */ }
            logout();
            window.location.href = "/login";
          }}
        >
          <LogOut size={17} />
          <span>{t("nav.logout")}</span>
        </button>
      </div>
    </aside>
    <nav className="mobile-tabs" aria-label={zh ? "常用页面" : "Quick navigation"}>
      {pages.filter(p => p.shortZh).map(p => (
        <Link key={p.path} href={p.path} aria-current={path === p.path ? "page" : undefined} onClick={() => setOpen(false)}>
          <p.icon size={20} aria-hidden="true" />
          <span>{zh ? p.shortZh : p.shortEn}</span>
        </Link>
      ))}
    </nav>
    </>
  );
}

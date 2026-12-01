"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Sidebar } from "./Sidebar";
import { useAuthStore, useAuthStorageSync } from "@/store/auth";
import { loginLink } from "@/lib/loginReturn";
import { authApi } from "@/lib/api";
import { useTranslation } from "@/i18n";

export function DashboardLayout({ children }: { children: React.ReactNode }) {
  useAuthStorageSync();
  const router = useRouter();
  const path = usePathname();
  const { isZh } = useTranslation();
  const { accessToken, hasHydrated, setUser, user } = useAuthStore();
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    if (!hasHydrated) return;
    if (!accessToken) {
      router.replace(loginLink());
      return;
    }
    let current = true;
    setFailed(false);
    authApi.getMe().then((profile) => {
      if (current) setUser(profile);
    }).catch(() => {
      if (current && useAuthStore.getState().accessToken) setFailed(true);
    });
    return () => { current = false; };
  }, [hasHydrated, accessToken, router, setUser, retry]);

  if (!hasHydrated || !accessToken || !user) {
    return (
      <main className="min-h-screen flex flex-col gap-4 items-center justify-center" aria-live="polite">
        {failed ? <>
          <p>{isZh ? "暂时连不上时间手帐。" : "Your journal is temporarily unavailable."}</p>
          <button className="quiet-button" onClick={() => setRetry((n) => n + 1)}>{isZh ? "重新连接" : "Reconnect"}</button>
        </> : <span>{isZh ? "正在打开手帐…" : "Opening your journal…"}</span>}
      </main>
    );
  }
  if (path === "/conversation" || path === "/conversation/") return <main key={user.id}>{children}</main>;
  return (
    <div className="app-frame" key={user.id}>
      <Sidebar />
      <main className="app-content">{children}</main>
    </div>
  );
}

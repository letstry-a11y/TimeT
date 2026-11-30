import type { Metadata, Viewport } from "next";
import "./globals.css";
import "./journal.css";
import { Toaster } from "react-hot-toast";

export const viewport: Viewport = { themeColor: "#101d2a", viewportFit: "cover" };

export const metadata: Metadata = {
  title: "TimeTracker",
  description: "个人时间手帐、目标与周期复盘",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="zh-CN">
      <body>
        {children}
        <Toaster position="top-center" toastOptions={{ style: { background: "var(--paper)", color: "var(--ink)", border: "1px solid var(--border)" } }} />
      </body>
    </html>
  );
}

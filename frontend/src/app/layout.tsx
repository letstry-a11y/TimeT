import type { Metadata, Viewport } from "next";
// Keep the existing cascade: journal defaults, Tailwind utilities, then the active palette.
import "./journal.css";
import "./globals.css";
import "./palette.css";
import { Toaster } from "react-hot-toast";

export const viewport: Viewport = { themeColor: [
  { media: "(prefers-color-scheme: light)", color: "#f8f8f2" },
  { media: "(prefers-color-scheme: dark)", color: "#101d2a" },
], viewportFit: "cover" };

export const metadata: Metadata = {
  title: "TimeTracker",
  description: "通过对话记录时间、管理目标，并将读书和工作的心得整理成知识树。",
  icons: { icon: "/timet-icon.png", apple: "/timet-icon.png" },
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

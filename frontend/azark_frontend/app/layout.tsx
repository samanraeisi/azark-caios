import type { Metadata } from "next";
import type { CSSProperties } from "react";
import "./globals.css";
import { cn } from "@/lib/utils";
import AzarkToaster from "@/components/ui/AzarkToaster";

const geist = { variable: "font-sans" };

export const metadata: Metadata = {
  title: "AZARK OS — Mission Control",
  description: "Autonomous Multi-Agent Operating System & Control Plane",
};

const ROOT_FONT_VARS: CSSProperties = {
  ["--font-geist-sans" as string]:
    "Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
  ["--font-geist-mono" as string]:
    "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="fa" dir="rtl" suppressHydrationWarning className={cn("dark h-full antialiased", "font-sans", geist.variable)} style={ROOT_FONT_VARS}>
      <body className="min-h-full flex flex-col bg-canvas text-ink-primary font-sans selection:bg-emerald-accent/20 selection:text-emerald-accent">
        {children}
        <AzarkToaster />
      </body>
    </html>
  );
}

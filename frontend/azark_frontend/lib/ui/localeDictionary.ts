import type { AzarkLocale } from "@/context/AzarkLocaleContext";

const faUiMessages: Record<string, string> = {
  ACTIVE: "فعال",
  "ACTIVE STREAM": "جریان فعال",
  "ALL CLEAR": "همه‌چیز امن است",
  ACCEPTED: "پذیرفته‌شده",
  CANCELLED: "لغوشده",
  COMPLETED: "تکمیل‌شده",
  CONNECTED: "متصل",
  DISCONNECTED: "قطع‌شده",
  FAILED: "ناموفق",
  HEALTHY: "سالم",
  IDLE: "بی‌کار",
  INTERRUPTED: "متوقف‌شده",
  OFFLINE: "آفلاین",
  OPEN: "باز",
  "OPEN BRIDGE": "پل باز",
  IN_PROGRESS: "در حال انجام",
  NONE: "هیچ‌کدام",
  NOT_REPORTED: "گزارش‌نشده",
  READY: "آماده",
  RECEIVED: "دریافت‌شده",
  REJECTED: "ردشده",
  RUNNING: "در حال اجرا",
  STALE: "قدیمی",
  UNKNOWN: "نامشخص",
  UNAVAILABLE: "در دسترس نیست",
  VERIFIED: "تأییدشده",
  "DRY-RUN": "اجرای آزمایشی",
  DEGRADED: "نیازمند بررسی",
  WAITING_APPROVAL: "در انتظار تأیید",
  "WAITING APPROVAL": "در انتظار تأیید",
  "AZARK CODE BUILDER": "سازنده کد آذارک",
  "ATLAS TABULAR ML SANDBOX": "محیط ایزوله یادگیری ماشین جدولی اطلس",
  "REGISTERED OPERATOR TOOLS": "ابزارهای اپراتور ثبت‌شده",
  "API & NETWORK ROUTES": "رابط‌های API و مسیرهای شبکه",
  "OPERATOR & AGENTS": "اپراتورها و عامل‌ها",
  "SENTINEL EGRESS": "پروکسی سنتینل",
  ISOLATED: "ایزوله کامل",
  "PARTIAL TELEMETRY": "تله‌متری ناقص",
  "TELEMETRY UNAVAILABLE": "تله‌متری در دسترس نیست",
  "ENGINE UNAVAILABLE": "موتور در دسترس نیست",
  "FAILED TO LOAD SYSTEM TELEMETRY": "بارگذاری تله‌متری سامانه ناموفق بود.",
};

export function translateUiMessage(value: string, locale: AzarkLocale): string {
  if (locale !== "fa") return value;
  return faUiMessages[value.trim().toUpperCase()] ?? value;
}

export function translateGatewayError(value: string, locale: AzarkLocale): string {
  if (
    locale !== "fa" ||
    !/(?:gateway|bad gateway|upstream|http 50[234]|failed to fetch|network error|load failed)/i.test(value)
  ) {
    return translateUiMessage(value, locale);
  }
  return "در دریافت وضعیت از دروازهٔ مرکزی خطایی رخ داد.";
}

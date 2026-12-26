import type { AzarkLocale } from "@/context/AzarkLocaleContext";

export interface ChatInputCopy {
  dir: "rtl" | "ltr";
  ariaLabel: string;
  placeholder: string;
}

const CHAT_INPUT_COPY: Record<AzarkLocale, ChatInputCopy> = {
  fa: {
    dir: "rtl",
    ariaLabel: "دستور به آزاک",
    placeholder: "دستور خود را به فارسی بنویسید یا از دستورهای سریع بالا انتخاب کنید...",
  },
  en: {
    dir: "ltr",
    ariaLabel: "Command instruction",
    placeholder: "Write a clear command in English, or choose a Quick Command above...",
  },
};

export function getChatInputCopy(locale: AzarkLocale): ChatInputCopy {
  return CHAT_INPUT_COPY[locale] ?? CHAT_INPUT_COPY.en;
}

export interface VoiceStatusCopy {
  ready: string;
  standbyAutoWake: string;
  waking: string;
  checking: string;
  unavailable: string;
}

const VOICE_STATUS_COPY: Record<AzarkLocale, VoiceStatusCopy> = {
  fa: {
    ready: "صوت آماده",
    standbyAutoWake: "صوت در حالت آماده‌باش (بیدارباش خودکار)",
    waking: "در حال بیدار کردن موتور صوتی...",
    checking: "در حال بررسی",
    unavailable: "صوت آفلاین",
  },
  en: {
    ready: "Voice Ready",
    standbyAutoWake: "Voice Standby (Auto-wake)",
    waking: "Waking voice engine...",
    checking: "Checking",
    unavailable: "Voice Offline",
  },
};

export function getVoiceStatusCopy(locale: string): VoiceStatusCopy {
  return VOICE_STATUS_COPY[locale === "fa" ? "fa" : "en"];
}

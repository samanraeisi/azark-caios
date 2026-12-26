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

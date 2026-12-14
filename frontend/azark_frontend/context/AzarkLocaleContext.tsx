"use client";

import React, { createContext, useCallback, useContext, useEffect, useState } from "react";

export type AzarkLocale = "fa" | "en";

interface AzarkLocaleContextValue {
  locale: AzarkLocale;
  isRtl: boolean;
  setLocale: (next: AzarkLocale) => void;
  toggleLocale: () => void;
}

const AzarkLocaleContext = createContext<AzarkLocaleContextValue>({
  locale: "fa",
  isRtl: true,
  setLocale: () => {},
  toggleLocale: () => {},
});

const STORAGE_KEY = "azark_ui_locale";

export function AzarkLocaleProvider({ children }: { children: React.ReactNode }) {
  const [locale, setLocaleState] = useState<AzarkLocale>(() => {
    if (typeof window === "undefined") return "fa";
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (saved === "fa" || saved === "en") return saved;
    } catch {
      // Ignore storage restrictions
    }
    return "fa";
  });

  useEffect(() => {
    const isRtl = locale === "fa";
    document.documentElement.lang = locale;
    document.documentElement.dir = isRtl ? "rtl" : "ltr";
    try {
      window.localStorage.setItem(STORAGE_KEY, locale);
    } catch {
      // Ignore storage restrictions
    }
  }, [locale]);

  const setLocale = useCallback((next: AzarkLocale) => {
    setLocaleState(next);
  }, []);

  const toggleLocale = useCallback(() => {
    setLocaleState((prev) => (prev === "fa" ? "en" : "fa"));
  }, []);

  return (
    <AzarkLocaleContext.Provider
      value={{
        locale,
        isRtl: locale === "fa",
        setLocale,
        toggleLocale,
      }}
    >
      {children}
    </AzarkLocaleContext.Provider>
  );
}

export function useAzarkLocale() {
  return useContext(AzarkLocaleContext);
}

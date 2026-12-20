"use client";

import React from "react";
import { Toaster } from "sonner";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";

/**
 * Global RTL-aware toast notification host backed by Sonner.
 */
export default function AzarkToaster() {
  const { isRtl } = useAzarkLocale();

  return (
    <Toaster
      dir={isRtl ? "rtl" : "ltr"}
      position={isRtl ? "bottom-left" : "bottom-right"}
      theme="light"
      richColors
      closeButton
      toastOptions={{
        style: {
          background: "var(--popover)",
          border: "1px solid var(--border-strong)",
          color: "var(--popover-foreground)",
          boxShadow: "var(--az-shadow-menu)",
          fontFamily: "var(--font-sans)",
        },
      }}
    />
  );
}

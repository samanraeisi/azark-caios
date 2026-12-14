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
      theme="dark"
      richColors
      closeButton
      toastOptions={{
        style: {
          background: "#0D131A",
          border: "1px solid #22313B",
          color: "#E5EDF1",
          fontFamily: "var(--font-sans)",
        },
      }}
    />
  );
}

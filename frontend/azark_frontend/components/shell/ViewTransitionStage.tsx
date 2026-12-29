"use client";

import React, { useState } from "react";
import { motion } from "framer-motion";
import type { PrimarySidebarTab } from "@/components/shell/PrimarySidebar";
import { cn } from "@/lib/ui/cn";

const TAB_ORDER: readonly PrimarySidebarTab[] = [
  "CHAT",
  "SHELL",
  "OVERVIEW",
  "DAG",
  "GRAPH",
  "MODELS",
  "ATLAS",
  "MEMORY",
  "SECURITY",
  "CODE_SYNAPSE",
  "COGNITIVE_ENGINE",
  "VAULT",
  "OFFLINE_SOURCES",
];

function computeDirection(prev: PrimarySidebarTab, next: PrimarySidebarTab): number {
  const prevIdx = TAB_ORDER.indexOf(prev);
  const nextIdx = TAB_ORDER.indexOf(next);
  if (prevIdx === -1 || nextIdx === -1 || prevIdx === nextIdx) return 1;
  return nextIdx > prevIdx ? 1 : -1;
}

const TRANSITION_SPEC = {
  duration: 0.2,
  ease: [0.22, 1, 0.36, 1] as const,
};

/**
 * Directional GPU-composited entrance for unmounted workspace views.
 * Uses transform & opacity only to keep transitions crisp on integrated GPUs.
 */
export function DirectionalTabPane({
  activeTab,
  children,
}: {
  activeTab: PrimarySidebarTab;
  children: React.ReactNode;
}) {
  const [navState, setNavState] = useState<{ tab: PrimarySidebarTab; dir: 1 | -1 | 0 }>({
    tab: activeTab,
    dir: 0,
  });
  if (navState.tab !== activeTab) {
    const nextDir = computeDirection(navState.tab, activeTab);
    setNavState({ tab: activeTab, dir: (nextDir === -1 ? -1 : nextDir === 1 ? 1 : 0) });
  }
  const dir = navState.dir;

  return (
    <motion.div
      key={activeTab}
      initial={{ opacity: 0, x: dir * 20, scale: 0.996 }}
      animate={{ opacity: 1, x: 0, scale: 1 }}
      transition={TRANSITION_SPEC}
      className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
    >
      {children}
    </motion.div>
  );
}

/**
 * Keep-Alive wrapper for Command Center so chat scroll, drafts, and threads
 * stay mounted while still animating smoothly on return.
 */
export function KeepAliveTabPane({
  active,
  activeTab,
  children,
}: {
  active: boolean;
  activeTab: PrimarySidebarTab;
  children: React.ReactNode;
}) {
  const [navState, setNavState] = useState<{ tab: PrimarySidebarTab; dir: 1 | -1 | 0 }>({
    tab: activeTab,
    dir: 0,
  });
  if (navState.tab !== activeTab) {
    const nextDir = computeDirection(navState.tab, activeTab);
    setNavState({ tab: activeTab, dir: (nextDir === -1 ? -1 : nextDir === 1 ? 1 : 0) });
  }
  const dir = navState.dir;

  return (
    <motion.div
      aria-hidden={!active}
      initial={false}
      animate={
        active
          ? { opacity: 1, x: 0, scale: 1 }
          : { opacity: 0, x: dir * -12, scale: 0.996 }
      }
      transition={TRANSITION_SPEC}
      className={cn(
        "flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden",
        !active && "hidden"
      )}
    >
      {children}
    </motion.div>
  );
}

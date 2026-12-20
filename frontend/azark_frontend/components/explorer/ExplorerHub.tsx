"use client";

import React from "react";
import dynamic from "next/dynamic";

export type ExplorerSubView = "graph" | "vault" | "memory" | "atlas";

export interface ExplorerHubProps {
  initialView?: ExplorerSubView;
  graphSlot: React.ReactNode;
  vaultSlot?: React.ReactNode;
  memorySlot: React.ReactNode;
  atlasSlot: React.ReactNode;
}

const VaultConsole = dynamic(() => import("@/components/vault/VaultConsole"), {
  ssr: false,
});

export default function ExplorerHub({
  initialView = "graph",
  graphSlot,
  vaultSlot,
  memorySlot,
  atlasSlot,
}: ExplorerHubProps) {
  const content = {
    graph: graphSlot,
    vault: vaultSlot ?? <VaultConsole />,
    memory: memorySlot,
    atlas: atlasSlot,
  }[initialView];

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-canvas text-foreground">
      {content}
    </div>
  );
}

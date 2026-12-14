"use client";

import React, { useState } from "react";
import { Plus, Send, Loader2 } from "lucide-react";
import { MemoryNodeType, MemoryInjectPayload } from "@/types/memory";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";

interface MemoryInjectorProps {
  onInject: (payload: MemoryInjectPayload) => Promise<void>;
}

export default function MemoryInjector({ onInject }: MemoryInjectorProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [type, setType] = useState<MemoryNodeType>("SEMANTIC_VECTOR");
  const [subject, setSubject] = useState("");
  const [content, setContent] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [statusMsg, setStatusMsg] = useState<{ tone: "ok" | "err"; text: string } | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!subject.trim() || !content.trim()) return;

    setStatusMsg(null);
    try {
      setIsSubmitting(true);
      await onInject({ type, subject: subject.trim(), content: content.trim() });
      setSubject("");
      setContent("");
      setStatusMsg({
        tone: "ok",
        text: isFa ? "گره دانش با موفقیت در پایگاه داده ذخیره شد." : "Knowledge node persisted to database.",
      });
    } catch (err: unknown) {
      setStatusMsg({
        tone: "err",
        text: err instanceof Error ? err.message : isFa ? "ذخیره در پایگاه داده ناموفق بود." : "Persistence failed.",
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      className="azark-panel azark-memory-injector space-y-3 rounded-xl border border-border-subtle bg-surface p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span className="flex items-center gap-1.5 text-sm font-semibold text-ink-primary">
          <Plus className="h-4 w-4 text-cyan-accent" />
          <span>{isFa ? "افزودن گره دانش ماندگار" : "Add persistent knowledge node"}</span>
        </span>
        <select
          value={type}
          onChange={(e) => setType(e.target.value as MemoryNodeType)}
          aria-label={isFa ? "مقصد ذخیره‌سازی حافظه" : "Memory destination"}
          className="azark-memory-select max-w-full rounded-md border border-input bg-canvas px-2.5 py-2 font-mono text-xs text-ink-primary focus:border-cyan-accent focus:outline-none"
        >
          <option value="SEMANTIC_VECTOR">
            {isFa ? "بردار معنایی (Qdrant :16333)" : "SEMANTIC_VECTOR (Qdrant :16333)"}
          </option>
          <option value="KNOWLEDGE_GRAPH">
            {isFa ? "گراف دانش (Neo4j)" : "KNOWLEDGE_GRAPH (Neo4j)"}
          </option>
          <option value="EPISODIC_FACT">
            {isFa ? "رویداد زمانی (PostgreSQL)" : "EPISODIC_FACT (PostgreSQL)"}
          </option>
        </select>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <Input
          type="text"
          dir="auto"
          aria-label={isFa ? "عنوان دانش" : "Knowledge subject"}
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
          placeholder={isFa ? "عنوان موضوع یا موجودیت..." : "Subject title..."}
          className="azark-memory-field"
        />
        <Input
          type="text"
          dir="auto"
          aria-label={isFa ? "محتوای دانش" : "Knowledge content"}
          value={content}
          onChange={(e) => setContent(e.target.value)}
          placeholder={
            isFa
              ? "متن دانش، توضیح معماری یا رابطه گرافی..."
              : "Vector content, architecture fact, or graph note..."
          }
          className="azark-memory-field md:col-span-2"
        />
      </div>

      {statusMsg && (
        <div
          className={`rounded-lg border px-3 py-1.5 font-mono text-[11px] ${
            statusMsg.tone === "ok"
              ? "border-lime-accent/35 bg-lime-accent/10 text-lime-accent"
              : "border-rose-accent/40 bg-rose-accent/10 text-rose-accent"
          }`}
        >
          {statusMsg.text}
        </div>
      )}

      <div className="flex justify-end">
        <Button
          type="submit"
          variant="outline"
          size="sm"
          disabled={isSubmitting || !subject.trim() || !content.trim()}
          className="azark-action-primary gap-1.5"
        >
          {isSubmitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
          <span>{isSubmitting ? (isFa ? "در حال ذخیره..." : "Saving...") : isFa ? "ذخیره در حافظه" : "Save to Memory"}</span>
        </Button>
      </div>
    </form>
  );
}

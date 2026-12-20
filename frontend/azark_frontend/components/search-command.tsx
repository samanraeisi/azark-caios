import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

export interface CommandItem {
  id: string;
  label: string;
  hint?: string;
  icon?: ReactNode;
  keywords?: string;
  shortcut?: string;
}

export interface CommandSection {
  id: string;
  heading: string;
  items: CommandItem[];
}

export interface SearchCommandProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sections: CommandSection[];
  recent?: string[];
  onSelect?: (item: CommandItem, section: CommandSection) => void;
  onQuerySubmit?: (query: string) => void;
  onQueryChange?: (query: string) => void;
  querySubmitLabel?: string;
  isQuerySubmitting?: boolean;
  keepOpenOnQuerySubmit?: boolean;
  children?: ReactNode;
  placeholder?: string;
  hotkey?: boolean;
  theme?: "light" | "dark";
  locale?: "en" | "fa";
  className?: string;
}

function fuzzyScore(query: string, text: string): { score: number; indices: number[] } | null {
  const normalizedQuery = query.toLowerCase().replace(/\s+/g, "");
  const normalizedText = text.toLowerCase();
  if (!normalizedQuery) return { score: 0, indices: [] };

  const substringIndex = normalizedText.indexOf(query.toLowerCase().trim());
  if (substringIndex >= 0) {
    return {
      score: 100 - substringIndex + query.length,
      indices: Array.from({ length: query.trim().length }, (_, index) => substringIndex + index),
    };
  }

  let textIndex = 0;
  let score = 0;
  let run = 0;
  const indices: number[] = [];
  for (const character of normalizedQuery) {
    const foundIndex = normalizedText.indexOf(character, textIndex);
    if (foundIndex < 0) return null;
    const atWordStart = foundIndex === 0 || /[\s\-_/.#]/.test(normalizedText[foundIndex - 1]);
    run = foundIndex === textIndex && indices.length ? run + 1 : 0;
    score += 1 + (atWordStart ? 6 : 0) + run * 3 - Math.min(foundIndex - textIndex, 6) * 0.2;
    indices.push(foundIndex);
    textIndex = foundIndex + 1;
  }
  return { score, indices };
}

function Highlight({ text, indices }: { text: string; indices: number[] }) {
  if (!indices.length) return <>{text}</>;
  const matched = new Set(indices);
  const fragments: ReactNode[] = [];
  let buffer = "";
  let isMatched = false;

  for (let index = 0; index < text.length; index += 1) {
    const nextMatched = matched.has(index);
    if (nextMatched !== isMatched && buffer) {
      fragments.push(isMatched ? <mark key={index}>{buffer}</mark> : buffer);
      buffer = "";
    }
    isMatched = nextMatched;
    buffer += text[index];
  }
  if (buffer) fragments.push(isMatched ? <mark key="end">{buffer}</mark> : buffer);
  return <>{fragments}</>;
}

export function SearchCommand({
  open,
  onOpenChange,
  sections,
  recent = [],
  onSelect,
  onQuerySubmit,
  onQueryChange,
  querySubmitLabel,
  isQuerySubmitting = false,
  keepOpenOnQuerySubmit = false,
  children,
  placeholder,
  hotkey = true,
  theme,
  locale = "en",
  className,
}: SearchCommandProps) {
  const id = useId();
  const isFa = locale === "fa";
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const [mouseActive, setMouseActive] = useState(false);

  const requestOpenChange = useCallback((nextOpen: boolean) => {
    setQuery("");
    setActiveIndex(0);
    onQueryChange?.("");
    onOpenChange(nextOpen);
  }, [onOpenChange, onQueryChange]);

  const submitQuery = useCallback(() => {
    const normalizedQuery = query.trim();
    if (!normalizedQuery || !onQuerySubmit || isQuerySubmitting) return;
    onQuerySubmit(normalizedQuery);
    if (!keepOpenOnQuerySubmit) requestOpenChange(false);
  }, [isQuerySubmitting, keepOpenOnQuerySubmit, onQuerySubmit, query, requestOpenChange]);

  useEffect(() => {
    if (!hotkey) return;
    const handleShortcut = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        requestOpenChange(!open);
      }
    };
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, [hotkey, open, requestOpenChange]);

  useEffect(() => {
    if (open) {
      openerRef.current = document.activeElement as HTMLElement | null;
      const timer = window.setTimeout(() => inputRef.current?.focus(), 20);
      return () => window.clearTimeout(timer);
    }
    openerRef.current?.focus?.();
  }, [open]);

  const groups = useMemo(() => {
    const allItems = sections.flatMap((section) =>
      section.items.map((item) => ({ item, section }))
    );
    if (!query.trim()) {
      const recentItems = recent
        .map((itemId) => allItems.find(({ item }) => item.id === itemId))
        .filter((entry): entry is (typeof allItems)[number] => Boolean(entry));
      const result = recentItems.length
        ? [{ section: recentItems[0].section, heading: isFa ? "اخیر" : "Recent", rows: recentItems.map(({ item }) => ({ item, indices: [] as number[] })) }]
        : [];
      sections.forEach((section) => {
        const remaining = section.items
          .filter((item) => !recent.includes(item.id))
          .slice(0, 4)
          .map((item) => ({ item, indices: [] as number[] }));
        if (remaining.length) result.push({ section, heading: section.heading, rows: remaining });
      });
      return result;
    }

    return sections
      .map((section) => {
        const rows = section.items
          .map((item) => {
            const labelMatch = fuzzyScore(query, item.label);
            const detailMatch = labelMatch
              ? null
              : fuzzyScore(query, `${item.keywords ?? ""} ${item.hint ?? ""}`);
            if (!labelMatch && !detailMatch) return null;
            return {
              item,
              indices: labelMatch?.indices ?? [],
              score: labelMatch ? labelMatch.score + 20 : (detailMatch?.score ?? 0),
            };
          })
          .filter((row): row is NonNullable<typeof row> => row !== null)
          .sort((a, b) => b.score - a.score);
        return { section, heading: section.heading, rows };
      })
      .filter((group) => group.rows.length > 0);
  }, [isFa, query, recent, sections]);

  const flat = useMemo(
    () => groups.flatMap((group) => group.rows.map((row) => ({ ...row, section: group.section }))),
    [groups]
  );
  const activeItemIndex = Math.min(activeIndex, Math.max(flat.length - 1, 0));

  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>(`[data-index="${activeItemIndex}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [activeItemIndex]);

  const run = useCallback(
    (index: number) => {
      const selected = flat[index];
      if (!selected) return;
      onSelect?.(selected.item, selected.section);
      requestOpenChange(false);
    },
    [flat, onSelect, requestOpenChange]
  );

  const handleKeyDown = (event: React.KeyboardEvent) => {
    setMouseActive(false);
    if (event.key === "Escape") {
      event.preventDefault();
      requestOpenChange(false);
      return;
    }
    if (event.key === "Tab") {
      const focusable = Array.from(
        event.currentTarget.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input:not(:disabled), select:not(:disabled), a[href], [tabindex]:not([tabindex="-1"])'
        )
      ).filter((element) => element.offsetParent !== null);
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!first || !last) {
        event.preventDefault();
        inputRef.current?.focus();
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
      return;
    }
    if (event.target !== inputRef.current) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((index) => (index + 1) % Math.max(flat.length, 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((index) => (index - 1 + flat.length) % Math.max(flat.length, 1));
    } else if (event.key === "Home") {
      event.preventDefault();
      setActiveIndex(0);
    } else if (event.key === "End") {
      event.preventDefault();
      setActiveIndex(Math.max(0, flat.length - 1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (flat.length === 0 && query.trim() && onQuerySubmit) {
        submitQuery();
      } else {
        run(activeItemIndex);
      }
    }
  };

  if (!open) return <style>{styles}</style>;

  let rowIndex = -1;
  const activeOptionId = flat.length ? `${id}-option-${activeItemIndex}` : undefined;
  return (
    <div className={`fd-search-command${className ? ` ${className}` : ""}`} dir={isFa ? "rtl" : "ltr"} data-theme={theme}>
      <style>{styles}</style>
      <button
        type="button"
        className="fd-search-command-scrim"
        onClick={() => requestOpenChange(false)}
        aria-label={isFa ? "بستن جستجو" : "Close search"}
      />
      <section
        className="fd-search-command-panel"
        role="dialog"
        aria-modal="true"
        aria-label={isFa ? "جستجو و اجرای فرمان" : "Search and run a command"}
        onKeyDown={handleKeyDown}
      >
        <div className="fd-search-command-field">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7" />
            <path d="m20 20-3.5-3.5" />
          </svg>
          <input
            ref={inputRef}
            role="combobox"
            aria-expanded="true"
            aria-controls={`${id}-list`}
            aria-activedescendant={activeOptionId}
            aria-autocomplete="list"
            autoComplete="off"
            spellCheck={false}
            placeholder={placeholder ?? (isFa ? "جستجو یا اجرای فرمان…" : "Search or run a command…")}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActiveIndex(0);
              onQueryChange?.(event.target.value);
            }}
          />
          {query && (
            <button
              type="button"
              className="fd-search-command-clear"
              aria-label={isFa ? "پاک کردن جستجو" : "Clear search"}
              onClick={() => {
                setQuery("");
                setActiveIndex(0);
                onQueryChange?.("");
                inputRef.current?.focus();
              }}
            >
              {isFa ? "پاک کردن" : "Clear"}
            </button>
          )}
          <kbd>Esc</kbd>
        </div>

        {children && (
          <div className="fd-search-command-content" role="region" aria-label={isFa ? "فیلتر و جزئیات جستجو" : "Search filters and details"}>
            {children}
          </div>
        )}

        {onQuerySubmit && query.trim() && (
          <div className="fd-search-command-submit-row">
            <button
              type="button"
              className="fd-search-command-submit"
              onClick={submitQuery}
              disabled={isQuerySubmitting}
            >
              <span>{isQuerySubmitting ? (isFa ? "در حال جستجو..." : "Searching...") : querySubmitLabel ?? (isFa ? "جستجو در این منبع" : "Search this source")}</span>
              <span className="fd-search-command-submit-query" dir="auto">{query.trim()}</span>
            </button>
          </div>
        )}

        <div
          ref={listRef}
          id={`${id}-list`}
          className="fd-search-command-list"
          role="listbox"
          aria-label={isFa ? "نتایج" : "Results"}
          onMouseMove={() => !mouseActive && setMouseActive(true)}
        >
          {flat.length === 0 ? (
            <div className="fd-search-command-empty">
              <p>{query.trim() ? (isFa ? `نتیجه‌ای برای «${query}» یافت نشد.` : `No command matches “${query}”.`) : (isFa ? "برای شروع تایپ کنید." : "Type to search.")}</p>
              {query.trim() && <span>{isFa ? "عبارت دیگری را جستجو کنید." : "Try another search term."}</span>}
            </div>
          ) : (
            groups.map((group) => (
              <div key={`${group.heading}-${group.section.id}`} role="group" aria-label={group.heading}>
                <h3 className="fd-search-command-heading">{group.heading}</h3>
                {group.rows.map((row) => {
                  rowIndex += 1;
                  const index = rowIndex;
                  return (
                    <button
                      key={`${row.item.id}-${group.heading}`}
                      id={`${id}-option-${index}`}
                      type="button"
                      role="option"
                      aria-selected={index === activeItemIndex}
                      data-index={index}
                      className="fd-search-command-option"
                      onMouseMove={() => mouseActive && setActiveIndex(index)}
                      onClick={() => run(index)}
                    >
                      <span className="fd-search-command-icon" aria-hidden="true">{row.item.icon}</span>
                      <span className="fd-search-command-copy">
                        <span className="fd-search-command-label">
                          <Highlight text={row.item.label} indices={row.indices} />
                        </span>
                        {row.item.hint && <span className="fd-search-command-hint">{row.item.hint}</span>}
                      </span>
                      {row.item.shortcut && <kbd>{row.item.shortcut}</kbd>}
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <footer className="fd-search-command-footer" aria-hidden="true">
          <span><kbd>↑</kbd><kbd>↓</kbd> {isFa ? "حرکت" : "navigate"}</span>
          <span><kbd>↵</kbd> {flat.length === 0 && onQuerySubmit && query.trim() ? (isFa ? "جستجو" : "search") : (isFa ? "انتخاب" : "select")}</span>
          <span><kbd>Esc</kbd> {isFa ? "بستن" : "close"}</span>
          <b>{isFa ? `${flat.length} نتیجه` : `${flat.length} ${flat.length === 1 ? "result" : "results"}`}</b>
        </footer>
        <span className="fd-search-command-sr" role="status" aria-live="polite">
          {isFa ? `${flat.length} نتیجه` : `${flat.length} results`}
        </span>
      </section>
    </div>
  );
}

const styles = `
.fd-search-command, .fd-search-command * { box-sizing: border-box; }
.fd-search-command {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: min(14vh, 7.5rem) 1rem 1rem;
  color: var(--foreground);
  font: 400 0.9375rem/1.4 var(--font-sans, ui-sans-serif, sans-serif);
}
.fd-search-command-scrim {
  position: absolute;
  inset: 0;
  border: 0;
  background: var(--az-overlay-bg);
}
.fd-search-command-panel {
  position: relative;
  display: flex;
  width: min(40rem, 100%);
  max-height: min(35rem, calc(100dvh - 2rem));
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border-strong);
  border-radius: 1rem;
  background: var(--popover);
  color: var(--popover-foreground);
  box-shadow: var(--az-shadow-dialog);
  animation: fd-search-in 180ms ease-out;
}
.fd-search-command-field {
  display: flex;
  min-height: 3.5rem;
  flex: none;
  align-items: center;
  gap: 0.75rem;
  padding-inline: 1rem;
  border-block-end: 1px solid var(--border);
  color: var(--muted-foreground);
}
.fd-search-command-field input {
  min-width: 0;
  height: 100%;
  flex: 1;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--foreground);
  font: inherit;
}
.fd-search-command-field input::placeholder { color: var(--muted-foreground); }
.fd-search-command-field input:focus-visible { outline: 2px solid var(--accent-primary); outline-offset: -2px; }
.fd-search-command button:focus-visible { outline: 2px solid var(--accent-primary); outline-offset: 2px; }
.fd-search-command kbd {
  display: inline-grid;
  min-width: 1.375rem;
  min-height: 1.375rem;
  place-items: center;
  padding-inline: 0.375rem;
  border: 1px solid var(--border);
  border-radius: 0.375rem;
  background: var(--surface-elevated);
  color: var(--muted-foreground);
  font: 500 0.6875rem/1 var(--font-mono, ui-monospace, monospace);
}
.fd-search-command-clear {
  min-height: 2rem;
  padding-inline: 0.5rem;
  border-radius: 0.375rem;
  background: transparent;
  color: var(--muted-foreground);
  cursor: pointer;
  font: inherit;
  font-size: 0.75rem;
}
.fd-search-command-clear:hover { background: var(--surface-elevated); color: var(--foreground); }
.fd-search-command-content {
  max-height: min(42vh, 20rem);
  flex: none;
  overflow: auto;
  padding: 0.75rem 1rem;
  border-block-end: 1px solid var(--border);
}
.fd-search-command-submit-row { flex: none; padding: 0.5rem 0.75rem 0; }
.fd-search-command-submit {
  display: flex;
  width: 100%;
  min-width: 0;
  min-height: 2.75rem;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-strong);
  border-radius: 0.625rem;
  background: color-mix(in srgb, var(--primary) 8%, var(--surface));
  color: var(--foreground);
  cursor: pointer;
  font: inherit;
  font-size: 0.8rem;
  text-align: start;
}
.fd-search-command-submit:hover:not(:disabled) { border-color: var(--primary); }
.fd-search-command-submit:disabled { cursor: progress; opacity: 0.7; }
.fd-search-command-submit-query { min-width: 0; overflow: hidden; color: var(--muted-foreground); text-overflow: ellipsis; white-space: nowrap; }
.fd-search-command-list { min-height: 0; flex: 1; overflow-y: auto; overscroll-behavior: contain; padding: 0.5rem; }
.fd-search-command-heading {
  padding: 0.625rem 0.75rem 0.375rem;
  color: var(--muted-foreground);
  font: 600 0.6875rem/1.2 var(--font-mono, ui-monospace, monospace);
  letter-spacing: 0.06em;
  text-transform: uppercase;
}
.fd-search-command-option {
  display: flex;
  width: 100%;
  min-width: 0;
  min-height: 3rem;
  align-items: center;
  gap: 0.75rem;
  padding: 0.5rem 0.75rem;
  border: 1px solid transparent;
  border-radius: 0.75rem;
  background: transparent;
  color: var(--foreground);
  cursor: pointer;
  text-align: start;
}
.fd-search-command-option[aria-selected="true"],
.fd-search-command-option:hover {
  border-color: color-mix(in srgb, var(--primary) 36%, var(--border));
  background: color-mix(in srgb, var(--primary) 10%, var(--surface));
}
.fd-search-command-icon {
  display: grid;
  width: 2rem;
  height: 2rem;
  flex: none;
  place-items: center;
  border: 1px solid var(--border);
  border-radius: 0.5rem;
  background: var(--surface);
  color: var(--primary);
}
.fd-search-command-copy { display: flex; min-width: 0; flex: 1; flex-direction: column; gap: 0.125rem; }
.fd-search-command-label { overflow: hidden; font-size: 0.875rem; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.fd-search-command-hint { overflow: hidden; color: var(--muted-foreground); font-size: 0.75rem; text-overflow: ellipsis; white-space: nowrap; }
.fd-search-command mark { background: transparent; color: var(--primary); font-weight: 700; text-decoration: underline; text-underline-offset: 0.125rem; }
.fd-search-command-empty { display: grid; gap: 0.375rem; padding: 2.5rem 1rem; color: var(--muted-foreground); text-align: center; }
.fd-search-command-empty p { color: var(--foreground); font-weight: 600; }
.fd-search-command-footer { display: flex; min-height: 2.75rem; flex: none; align-items: center; gap: 1rem; padding-inline: 1rem; border-block-start: 1px solid var(--border); color: var(--muted-foreground); font-size: 0.6875rem; }
.fd-search-command-footer span { display: inline-flex; align-items: center; gap: 0.25rem; }
.fd-search-command-footer b { margin-inline-start: auto; font-weight: 500; font-variant-numeric: tabular-nums; }
.fd-search-command-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
@keyframes fd-search-in { from { opacity: 0; transform: translateY(-0.5rem); } }
@media (max-width: 560px) {
  .fd-search-command { padding: 0.5rem; }
  .fd-search-command-panel { max-height: calc(100dvh - 1rem); }
  .fd-search-command-footer span:nth-child(n + 2) { display: none; }
}
@media (prefers-reduced-motion: reduce) { .fd-search-command-panel { animation: none; } }
@media (prefers-reduced-transparency: reduce), (prefers-contrast: more) {
  .fd-search-command-panel { box-shadow: 0 0 0 1px var(--border-strong); }
}
`;

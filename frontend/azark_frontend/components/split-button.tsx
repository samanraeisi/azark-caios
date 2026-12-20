"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent, ReactNode } from "react";

export interface SplitItem {
  id: string;
  label: string;
  description?: string;
  icon?: ReactNode;
  shortcut?: string;
  danger?: boolean;
  disabled?: boolean;
  separatorBefore?: boolean;
}

export interface SplitButtonProps {
  label: ReactNode;
  items: SplitItem[];
  onPrimary?: () => void;
  onSelect?: (item: SplitItem) => void;
  variant?: "primary" | "secondary";
  size?: "md" | "lg";
  icon?: ReactNode;
  align?: "start" | "end";
  menuLabel?: string;
  groupLabel?: string;
  disabled?: boolean;
  primaryDisabled?: boolean;
  menuDisabled?: boolean;
  theme?: "light" | "dark";
  className?: string;
}

export function SplitButton({
  label,
  items,
  onPrimary,
  onSelect,
  variant = "primary",
  size = "md",
  icon,
  align = "end",
  menuLabel = "More actions",
  groupLabel,
  disabled = false,
  primaryDisabled = false,
  menuDisabled = false,
  theme,
  className,
}: SplitButtonProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLSpanElement>(null);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const typeahead = useRef({ value: "", timeout: 0 });

  const focusItem = useCallback((index: number) => {
    const enabled = menuRef.current?.querySelectorAll<HTMLButtonElement>(
      '[role="menuitem"]:not(:disabled)'
    );
    if (!enabled?.length) return;
    enabled[(index + enabled.length) % enabled.length].focus();
  }, []);

  const closeMenu = useCallback((restoreFocus = false) => {
    setOpen(false);
    if (restoreFocus) toggleRef.current?.focus();
  }, []);

  const openMenu = (edge: "first" | "last") => {
    if (disabled || items.length === 0) return;
    setOpen(true);
    window.requestAnimationFrame(() => focusItem(edge === "first" ? 0 : -1));
  };

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", handlePointerDown);
    return () => document.removeEventListener("pointerdown", handlePointerDown);
  }, [open]);

  useEffect(
    () => () => window.clearTimeout(typeahead.current.timeout),
    []
  );

  const handleToggleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      openMenu("first");
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      openMenu("last");
    }
  };

  const handleMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const enabled = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>(
        '[role="menuitem"]:not(:disabled)'
      ) ?? []
    );
    const currentIndex = enabled.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusItem(currentIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      focusItem(currentIndex - 1);
    } else if (event.key === "Home") {
      event.preventDefault();
      focusItem(0);
    } else if (event.key === "End") {
      event.preventDefault();
      focusItem(-1);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeMenu(true);
    } else if (event.key === "Tab") {
      closeMenu();
    } else if (event.key.length === 1 && /\S/.test(event.key)) {
      const current = typeahead.current;
      window.clearTimeout(current.timeout);
      current.value += event.key.toLocaleLowerCase();
      current.timeout = window.setTimeout(() => {
        current.value = "";
      }, 600);
      const matchIndex = enabled.findIndex((item) =>
        (item.textContent ?? "").trim().toLocaleLowerCase().startsWith(current.value)
      );
      if (matchIndex >= 0) focusItem(matchIndex);
    }
  };

  const selectItem = (item: SplitItem) => {
    closeMenu(true);
    onSelect?.(item);
  };

  return (
    <span
      ref={rootRef}
      className={`az-split-button${className ? ` ${className}` : ""}`}
      data-variant={variant}
      data-size={size}
      data-align={align}
      data-open={open || undefined}
      data-theme={theme}
    >
      <style>{styles}</style>
      <span className="az-split-button-group" role="group" aria-label={groupLabel}>
        <button
          type="button"
          className="az-split-button-primary"
          disabled={disabled || primaryDisabled || !onPrimary}
          onClick={onPrimary}
        >
          {icon && <span className="az-split-button-icon" aria-hidden="true">{icon}</span>}
          <span>{label}</span>
        </button>
        <button
          ref={toggleRef}
          type="button"
          className="az-split-button-toggle"
          aria-label={menuLabel}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          disabled={disabled || menuDisabled || items.length === 0}
          onClick={() => (open ? closeMenu() : openMenu("first"))}
          onKeyDown={handleToggleKeyDown}
        >
          <svg
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
      </span>

      {open && (
        <div
          ref={menuRef}
          id={menuId}
          className="az-split-button-menu"
          role="menu"
          aria-label={menuLabel}
          onKeyDown={handleMenuKeyDown}
        >
          {items.map((item) => (
            <div
              key={item.id}
              className="az-split-button-row"
              data-separator={item.separatorBefore || undefined}
            >
              <button
                type="button"
                role="menuitem"
                className="az-split-button-item"
                data-danger={item.danger || undefined}
                disabled={item.disabled}
                tabIndex={-1}
                onClick={() => selectItem(item)}
              >
                {item.icon && <span className="az-split-button-icon" aria-hidden="true">{item.icon}</span>}
                <span className="az-split-button-copy">
                  <span>{item.label}</span>
                  {item.description && (
                    <span className="az-split-button-description">{item.description}</span>
                  )}
                </span>
                {item.shortcut && <kbd>{item.shortcut}</kbd>}
              </button>
            </div>
          ))}
        </div>
      )}
    </span>
  );
}

const styles = `
.az-split-button,.az-split-button *{box-sizing:border-box}
.az-split-button{position:relative;display:inline-flex;max-width:100%;vertical-align:middle;color:var(--text-primary)}
.az-split-button-group{display:inline-flex;min-height:44px;max-width:100%;align-items:stretch;overflow:visible;border:1px solid var(--accent-primary);border-radius:9999px;background:var(--accent-primary);color:var(--accent-primary-foreground)}
.az-split-button[data-variant="secondary"] .az-split-button-group{border-color:var(--border-strong);background:var(--bg-surface);color:var(--text-primary)}
.az-split-button-primary,.az-split-button-toggle{display:inline-flex;min-height:44px;align-items:center;justify-content:center;gap:.5rem;border:0;background:transparent;color:inherit;font:inherit;cursor:pointer}
.az-split-button-primary{min-width:0;padding-inline:1rem;border-start-start-radius:9999px;border-end-start-radius:9999px;font-size:.8rem;font-weight:600;white-space:nowrap}
.az-split-button-toggle{width:44px;flex:none;border-inline-start:1px solid color-mix(in srgb,currentColor 25%,transparent);border-start-end-radius:9999px;border-end-end-radius:9999px}
.az-split-button[data-size="lg"] .az-split-button-group,.az-split-button[data-size="lg"] .az-split-button-primary,.az-split-button[data-size="lg"] .az-split-button-toggle{min-height:48px}
.az-split-button[data-size="lg"] .az-split-button-primary{padding-inline:1.25rem;font-size:.9rem}
.az-split-button-primary:hover:not(:disabled),.az-split-button-toggle:hover:not(:disabled){background:color-mix(in srgb,currentColor 10%,transparent)}
.az-split-button[data-variant="primary"] .az-split-button-primary:hover:not(:disabled),.az-split-button[data-variant="primary"] .az-split-button-toggle:hover:not(:disabled){background:color-mix(in srgb,var(--accent-primary-foreground) 12%,transparent)}
.az-split-button-primary:active:not(:disabled),.az-split-button-toggle:active:not(:disabled){background:color-mix(in srgb,currentColor 16%,transparent)}
.az-split-button :is(button):focus-visible{position:relative;z-index:1;outline:2px solid var(--accent-primary);outline-offset:3px}
.az-split-button :is(button):disabled{cursor:not-allowed;opacity:.5}
.az-split-button-icon{display:inline-grid;width:1rem;height:1rem;flex:none;place-items:center}
.az-split-button-icon svg{width:100%;height:100%}
.az-split-button-menu{position:absolute;z-index:30;inset-block-start:calc(100% + .4rem);min-width:min(18rem,calc(100vw - 2rem));max-width:calc(100vw - 2rem);max-height:min(70vh,28rem);overflow:auto;padding:.35rem;border:1px solid var(--border-strong);border-radius:.75rem;background:var(--bg-popover,var(--bg-surface));color:var(--text-primary);box-shadow:var(--az-shadow-menu)}
.az-split-button[data-align="end"] .az-split-button-menu{inset-inline-end:0}
.az-split-button[data-align="start"] .az-split-button-menu{inset-inline-start:0}
.az-split-button-row[data-separator]{margin-block-start:.35rem;padding-block-start:.35rem;border-block-start:1px solid var(--border-subtle)}
.az-split-button-item{display:flex;width:100%;min-height:44px;align-items:center;gap:.65rem;padding:.55rem .65rem;border:0;border-radius:.5rem;background:transparent;color:var(--text-primary);font:inherit;text-align:start;cursor:pointer}
.az-split-button-item:hover:not(:disabled),.az-split-button-item:focus-visible{background:var(--bg-surface-elevated)}
.az-split-button-item:focus-visible{outline:2px solid var(--accent-primary);outline-offset:1px}
.az-split-button-item:disabled{cursor:not-allowed;opacity:.5}
.az-split-button-item[data-danger]{color:var(--accent-danger)}
.az-split-button-copy{display:grid;min-width:0;flex:1;gap:.15rem;font-size:.8rem}
.az-split-button-description{color:var(--text-secondary);font-size:.7rem;line-height:1.4}
.az-split-button-item kbd{padding:.2rem .35rem;border:1px solid var(--border-subtle);border-radius:.3rem;color:var(--text-secondary);font:500 .65rem/1 ui-monospace,monospace}
@media(prefers-reduced-motion:reduce){.az-split-button *{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
`;

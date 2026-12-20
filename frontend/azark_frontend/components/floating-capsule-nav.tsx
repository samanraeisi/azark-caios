"use client";

import { useEffect, useId, useRef, useState } from "react";

export interface FcnLink {
  label: string;
  href: string;
}

export interface FloatingCapsuleNavProps {
  brand?: string;
  links: FcnLink[];
  cta: { label: string; href: string };
  themeLabel: string;
  themeValue: string;
  onToggleTheme: () => void;
  localeTarget: string;
  localeLabel: string;
  onToggleLocale: () => void;
}

export function FloatingCapsuleNav({
  brand = "AZARK OS",
  links,
  cta,
  themeLabel,
  themeValue,
  onToggleTheme,
  localeTarget,
  localeLabel,
  onToggleLocale,
}: FloatingCapsuleNavProps) {
  const menuId = useId();
  const rootRef = useRef<HTMLElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const firstItem = menuRef.current?.querySelector<HTMLElement>("a,button");
    firstItem?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
        return;
      }
      if (event.key !== "Tab" || !menuRef.current) return;
      const controls = [
        triggerRef.current,
        ...menuRef.current.querySelectorAll<HTMLElement>("a,button"),
      ].filter((item): item is HTMLElement => item !== null);
      const index = controls.indexOf(document.activeElement as HTMLElement);
      if (event.shiftKey && index <= 0) {
        event.preventDefault();
        controls.at(-1)?.focus();
      } else if (!event.shiftKey && index === controls.length - 1) {
        event.preventDefault();
        controls[0]?.focus();
      }
    };
    const media = window.matchMedia("(min-width: 760px)");
    const closeOnDesktop = () => media.matches && setOpen(false);
    document.addEventListener("keydown", onKeyDown);
    media.addEventListener("change", closeOnDesktop);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      media.removeEventListener("change", closeOnDesktop);
    };
  }, [open]);

  return (
    <header ref={rootRef} className="az-fcn">
      <style>{styles}</style>
      <div className="az-fcn-inner">
        <a className="az-fcn-brand" href="#top">
          <span className="az-fcn-mark" aria-hidden="true">A</span>
          <span>{brand}</span>
        </a>
        <nav className="az-fcn-links" aria-label="Main navigation">
          {links.map((link) => (
            <a key={link.href} href={link.href}>{link.label}</a>
          ))}
        </nav>
        <div className="az-fcn-actions">
          <button type="button" onClick={onToggleTheme} aria-label={themeLabel} className="az-fcn-control">
            {themeValue}
          </button>
          <button type="button" onClick={onToggleLocale} aria-label={`${localeTarget} ${localeLabel}`} className="az-fcn-control">
            {localeTarget}
          </button>
          <a className="az-fcn-cta" href={cta.href}>{cta.label}</a>
          <button
            ref={triggerRef}
            className="az-fcn-toggle"
            type="button"
            aria-expanded={open}
            aria-controls={menuId}
            aria-label={open ? "Close navigation" : "Open navigation"}
            onClick={() => setOpen((value) => !value)}
          >
            <span />
            <span />
          </button>
        </div>
      </div>
      {open && <button className="az-fcn-scrim" type="button" aria-label="Close navigation" onClick={() => setOpen(false)} />}
      <div ref={menuRef} id={menuId} className="az-fcn-menu" hidden={!open}>
        <nav aria-label="Mobile navigation">
          {links.map((link) => (
            <a key={link.href} href={link.href} onClick={() => setOpen(false)}>{link.label}</a>
          ))}
        </nav>
        <div className="az-fcn-menu-actions">
          <button type="button" onClick={onToggleTheme} className="az-fcn-control">{themeValue}</button>
          <button type="button" onClick={onToggleLocale} aria-label={`${localeTarget} ${localeLabel}`} className="az-fcn-control">{localeTarget}</button>
          <a className="az-fcn-cta" href={cta.href}>{cta.label}</a>
        </div>
      </div>
    </header>
  );
}

const styles = `
.az-fcn,.az-fcn *{box-sizing:border-box}
.az-fcn{position:sticky;inset-block-start:0;z-index:50;min-height:64px;color:var(--text-primary);background:color-mix(in srgb,var(--bg-surface) 96%,transparent);border-block-end:1px solid var(--border-subtle)}
.az-fcn-inner{display:flex;align-items:center;justify-content:space-between;gap:16px;max-width:80rem;min-height:64px;margin-inline:auto;padding-inline:clamp(16px,4vw,48px)}
.az-fcn-brand{display:inline-flex;align-items:center;gap:10px;color:var(--text-primary);font-weight:700;text-decoration:none;white-space:nowrap}
.az-fcn-mark{display:grid;width:32px;height:32px;place-items:center;border:1px solid var(--border-subtle);border-radius:10px;color:var(--accent-primary);background:var(--bg-surface-elevated)}
.az-fcn-links,.az-fcn-actions{display:flex;align-items:center;gap:8px}
.az-fcn-links a{padding:10px;color:var(--text-secondary);text-decoration:none}
.az-fcn-links a:hover{color:var(--text-primary)}
.az-fcn-control,.az-fcn-cta,.az-fcn-toggle{display:inline-flex;min-width:44px;min-height:44px;align-items:center;justify-content:center;gap:8px;padding-inline:12px;border:1px solid var(--border-subtle);border-radius:999px;color:var(--text-primary);background:var(--bg-surface);font:inherit;text-decoration:none;cursor:pointer}
.az-fcn-cta{border-color:var(--accent-primary);color:var(--accent-primary-foreground);background:var(--accent-primary);font-weight:650}
.az-fcn-control:hover,.az-fcn-toggle:hover{background:var(--bg-surface-elevated)}
.az-fcn-cta:hover{filter:brightness(.96)}
.az-fcn :is(a,button):focus-visible{outline:2px solid var(--accent-primary);outline-offset:2px}
.az-fcn-toggle,.az-fcn-menu,.az-fcn-scrim{display:none}
.az-fcn-toggle span{position:absolute;width:16px;height:2px;border-radius:2px;background:currentColor}
.az-fcn-toggle span:first-child{transform:translateY(-3px)}
.az-fcn-toggle span:last-child{transform:translateY(3px)}
@media(max-width:759px){.az-fcn-links,.az-fcn-actions>.az-fcn-control,.az-fcn-actions>.az-fcn-cta{display:none}.az-fcn-toggle{position:relative;display:inline-flex}.az-fcn-scrim{position:fixed;inset:64px 0 0;z-index:-1;display:block;border:0;background:var(--az-overlay-bg)}.az-fcn-menu:not([hidden]){position:absolute;inset-inline:12px;inset-block-start:60px;display:block;padding:12px;border:1px solid var(--border-subtle);border-radius:16px;background:var(--bg-surface);box-shadow:var(--az-shadow-dialog)}.az-fcn-menu nav{display:grid;gap:4px}.az-fcn-menu nav a{min-height:44px;display:flex;align-items:center;padding-inline:12px;border-radius:8px;color:var(--text-primary);text-decoration:none}.az-fcn-menu nav a:hover{background:var(--bg-surface-elevated)}.az-fcn-menu-actions{display:flex;flex-wrap:wrap;gap:8px;margin-block-start:12px;padding-block-start:12px;border-block-start:1px solid var(--border-subtle)}}
@media(prefers-reduced-motion:reduce){.az-fcn *{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
`;

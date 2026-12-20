import type { ReactNode } from "react";

export type CmdKind = "codebase" | "thread" | "action" | "view";

export interface CmdItem {
  id: string;
  label: string;
  kind: CmdKind;
  hint?: string;
  badge?: string;
  icon?: ReactNode;
}

export interface CmdGroup {
  heading: string;
  items: CmdItem[];
}

export interface CommandNavProps {
  groups: CmdGroup[];
  listId: string;
  activeIndex: number;
  onActiveIndexChange: (index: number) => void;
  onRun: (item: CmdItem) => void;
  emptyState: ReactNode;
  ariaLabel: string;
}

export function CommandNav({
  groups,
  listId,
  activeIndex,
  onActiveIndexChange,
  onRun,
  emptyState,
  ariaLabel,
}: CommandNavProps) {
  let index = -1;

  return (
    <div id={listId} className="az-command-nav" role="listbox" aria-label={ariaLabel}>
      {groups.length === 0 ? (
        <div className="az-command-nav-empty">{emptyState}</div>
      ) : (
        groups.map((group) => (
          <div
            key={group.heading}
            className="az-command-nav-group"
            role="group"
            aria-label={group.heading}
          >
            <h3 className="az-command-nav-heading">{group.heading}</h3>
            {group.items.map((item) => {
              index += 1;
              const itemIndex = index;
              const isActive = itemIndex === activeIndex;

              return (
                <button
                  key={item.id}
                  id={`${listId}-option-${itemIndex}`}
                  type="button"
                  role="option"
                  aria-selected={isActive}
                  className="az-command-nav-option"
                  data-active={isActive || undefined}
                  onMouseEnter={() => onActiveIndexChange(itemIndex)}
                  onClick={() => onRun(item)}
                >
                  <span className="az-command-nav-icon" aria-hidden="true">
                    {item.icon}
                  </span>
                  <span className="az-command-nav-copy">
                    <span className="az-command-nav-label">{item.label}</span>
                    {item.hint && <span className="az-command-nav-hint">{item.hint}</span>}
                  </span>
                  {item.badge && <span className="az-command-nav-badge">{item.badge}</span>}
                </button>
              );
            })}
          </div>
        ))
      )}
      <style>{styles}</style>
    </div>
  );
}

const styles = `
.az-command-nav {
  --cmd-hover: color-mix(in srgb, var(--surface-elevated) 78%, transparent);
  --cmd-active: color-mix(in srgb, var(--primary) 12%, var(--surface));
  min-width: 0;
  padding: 0.5rem;
  color: var(--foreground);
}
.az-command-nav-group + .az-command-nav-group { margin-block-start: 0.375rem; }
.az-command-nav-heading {
  padding: 0.625rem 0.75rem 0.375rem;
  color: var(--muted-foreground);
  font: 600 0.6875rem/1.2 var(--font-mono, ui-monospace, monospace);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.az-command-nav-option {
  display: flex;
  width: 100%;
  min-width: 0;
  min-height: 2.75rem;
  align-items: center;
  gap: 0.75rem;
  padding: 0.5rem 0.75rem;
  border: 1px solid transparent;
  border-radius: 0.625rem;
  background: transparent;
  color: var(--foreground);
  cursor: pointer;
  text-align: start;
  transition: background-color 120ms ease, border-color 120ms ease;
}
.az-command-nav-option:hover,
.az-command-nav-option[data-active] {
  border-color: color-mix(in srgb, var(--primary) 35%, var(--border));
  background: var(--cmd-active);
}
.az-command-nav-option:focus-visible {
  outline: 2px solid var(--accent-primary);
  outline-offset: 2px;
}
.az-command-nav-icon {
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
.az-command-nav-copy {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 0.125rem;
}
.az-command-nav-label {
  overflow: hidden;
  font-size: 0.875rem;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.az-command-nav-hint {
  overflow: hidden;
  color: var(--muted-foreground);
  font-size: 0.75rem;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.az-command-nav-badge {
  flex: none;
  padding: 0.125rem 0.375rem;
  border: 1px solid var(--border);
  border-radius: 0.375rem;
  color: var(--muted-foreground);
  font: 500 0.625rem/1.2 var(--font-mono, ui-monospace, monospace);
}
.az-command-nav-empty {
  padding: 2.5rem 1rem;
  color: var(--muted-foreground);
  font-size: 0.8125rem;
  text-align: center;
}
@media (prefers-reduced-motion: reduce) {
  .az-command-nav-option { transition: none; }
}
`;

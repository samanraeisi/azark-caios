"use client";

import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";

export interface ExpandableColumn<T> {
  key: string;
  header: string;
  align?: "left" | "right" | "center";
  width?: number | string;
  render?: (row: T) => ReactNode;
  narrowHide?: boolean;
}

export interface ExpandableTableProps<T> {
  data: T[];
  columns: ExpandableColumn<T>[];
  getRowId: (row: T) => string;
  renderDetail: (row: T) => ReactNode;
  caption: string;
  single?: boolean;
  defaultExpanded?: string[];
  expanded?: string[];
  onExpandedChange?: (ids: string[]) => void;
  rowLabel?: (row: T) => string;
  theme?: "light" | "dark";
  className?: string;
}

function useNarrow(maxWidth: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const update = () => setNarrow(element.clientWidth <= maxWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, [maxWidth]);
  return [ref, narrow] as const;
}

export function ExpandableTable<T>({
  data,
  columns,
  getRowId,
  renderDetail,
  caption,
  single = false,
  defaultExpanded = [],
  expanded,
  onExpandedChange,
  rowLabel,
  theme,
  className,
}: ExpandableTableProps<T>) {
  const uid = useId();
  const [containerRef, isNarrow] = useNarrow(720);
  const [internalExpanded, setInternalExpanded] = useState(defaultExpanded);
  const expandedIds = expanded ?? internalExpanded;
  const visibleColumns = isNarrow ? columns.filter((column) => !column.narrowHide) : columns;

  const toggle = (id: string) => {
    const next = expandedIds.includes(id)
      ? expandedIds.filter((current) => current !== id)
      : single
        ? [id]
        : [...expandedIds, id];
    if (expanded === undefined) setInternalExpanded(next);
    onExpandedChange?.(next);
  };

  return (
    <div className={`az-expandable-table${className ? ` ${className}` : ""}`} data-theme={theme}>
      <style>{styles}</style>
      <div className="az-expandable-card" ref={containerRef}>
        <div className="az-expandable-scroll" role="region" aria-label={`${caption}, scrollable`} tabIndex={0}>
          <table>
            <caption className="az-expandable-sr">{caption}</caption>
            <thead>
              <tr>
                <th scope="col" className="az-expandable-control-col"><span className="az-expandable-sr">Details</span></th>
                {visibleColumns.map((column) => (
                  <th
                    key={column.key}
                    scope="col"
                    data-align={column.align === "right" ? "end" : column.align === "center" ? "center" : "start"}
                    data-hidden={column.narrowHide || undefined}
                    style={column.width ? { width: column.width } : undefined}
                  >
                    {column.header}
                  </th>
                ))}
              </tr>
            </thead>
            {data.map((row, index) => {
              const id = getRowId(row);
              const isOpen = expandedIds.includes(id);
              const buttonId = `${uid}-button-${index}`;
              const panelId = `${uid}-panel-${index}`;
              return (
                <tbody key={id} data-open={isOpen || undefined}>
                  <tr className="az-expandable-row" onClick={(event) => {
                    if ((event.target as HTMLElement).closest("button,a,input,select,textarea,[role=button]")) return;
                    toggle(id);
                  }}>
                    <td className="az-expandable-disclosure">
                      <button
                        id={buttonId}
                        type="button"
                        aria-expanded={isOpen}
                        aria-controls={panelId}
                        aria-label={rowLabel?.(row) ?? `Toggle details for row ${index + 1}`}
                        onClick={() => toggle(id)}
                      >
                        <span aria-hidden="true">›</span>
                      </button>
                    </td>
                    {visibleColumns.map((column) => (
                      <td key={column.key} data-align={column.align === "right" ? "end" : column.align === "center" ? "center" : "start"} data-hidden={column.narrowHide || undefined}>
                        {column.render ? column.render(row) : String((row as Record<string, unknown>)[column.key] ?? "")}
                      </td>
                    ))}
                  </tr>
                  <tr className="az-expandable-detail-row">
                    <td colSpan={visibleColumns.length + 1}>
                      <div id={panelId} role="region" aria-labelledby={buttonId} hidden={!isOpen}>
                        <div className="az-expandable-detail">{renderDetail(row)}</div>
                      </div>
                    </td>
                  </tr>
                </tbody>
              );
            })}
          </table>
        </div>
      </div>
    </div>
  );
}

const styles = `
.az-expandable-table,.az-expandable-table *{box-sizing:border-box}
.az-expandable-table{width:100%;min-width:0;color:var(--text-primary);font-size:.82rem}
.az-expandable-card{container-type:inline-size;min-width:0;overflow:hidden;border:1px solid var(--border-subtle);border-radius:12px;background:var(--bg-surface)}
.az-expandable-scroll{max-width:100%;overflow-x:auto}
.az-expandable-scroll:focus-visible{outline:2px solid var(--accent-primary);outline-offset:-2px}
.az-expandable-table table{width:100%;min-width:460px;border-collapse:separate;border-spacing:0;table-layout:fixed}
.az-expandable-table th{height:40px;padding-inline:12px;color:var(--text-secondary);background:var(--bg-surface-elevated);font-size:.72rem;font-weight:600;text-align:start;box-shadow:inset 0 -1px 0 var(--border-subtle)}
.az-expandable-table th[data-align="end"],.az-expandable-table td[data-align="end"]{text-align:end}
.az-expandable-table th[data-align="center"],.az-expandable-table td[data-align="center"]{text-align:center}
.az-expandable-table .az-expandable-control-col{width:52px}
.az-expandable-table td{height:52px;padding-inline:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;box-shadow:inset 0 -1px 0 var(--border-subtle)}
.az-expandable-table tbody[data-open] td{background:var(--bg-surface-subtle)}
.az-expandable-row{cursor:pointer}
.az-expandable-row:hover td{background:var(--bg-surface-elevated)}
.az-expandable-disclosure{width:52px;text-align:center}
.az-expandable-disclosure button{display:inline-grid;width:40px;height:40px;place-items:center;border:1px solid transparent;border-radius:8px;color:var(--text-secondary);background:transparent;font-size:1.35rem;cursor:pointer}
.az-expandable-disclosure button[aria-expanded="true"] span{transform:rotate(90deg)}
.az-expandable-disclosure button:hover{border-color:var(--border-subtle);background:var(--bg-surface)}
.az-expandable-table button:focus-visible{outline:2px solid var(--accent-primary);outline-offset:2px}
.az-expandable-detail-row td{height:auto;padding:0;white-space:normal;background:var(--bg-surface-subtle)}
.az-expandable-detail{padding:16px 20px;border-block-end:1px solid var(--border-subtle)}
.az-expandable-sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
@container (max-width:720px){.az-expandable-table table{min-width:0}.az-expandable-table [data-hidden]{display:none}}
@media(prefers-reduced-motion:reduce){.az-expandable-table *{transition:none!important;animation:none!important}}
`;

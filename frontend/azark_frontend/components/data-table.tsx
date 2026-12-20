import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

export interface DataTableColumn<T> {
  key: string;
  header: string;
  align?: "left" | "right" | "center";
  width?: number | string;
  sortValue?: (row: T) => string | number;
  render?: (row: T) => ReactNode;
  narrowHide?: boolean;
  numeric?: boolean;
}

export interface DataTableProps<T> {
  data: T[];
  columns: DataTableColumn<T>[];
  getRowId: (row: T) => string;
  pageSize?: number;
  loading?: boolean;
  selectable?: boolean;
  bulkActions?: (ctx: { ids: string[]; clear: () => void }) => ReactNode;
  empty?: ReactNode;
  caption: string;
  maxHeight?: number;
  initialSort?: { key: string; dir: "asc" | "desc" };
  noun?: [string, string];
  theme?: "light" | "dark";
  locale?: "en" | "fa";
  className?: string;
}

type SortDirection = "asc" | "desc";

function useNarrow(maxWidth: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [isNarrow, setIsNarrow] = useState(false);

  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const update = () => setIsNarrow(element.clientWidth <= maxWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, [maxWidth]);

  return [ref, isNarrow] as const;
}

export function DataTable<T>({
  data,
  columns,
  getRowId,
  pageSize = 8,
  loading = false,
  selectable = true,
  bulkActions,
  empty,
  caption,
  maxHeight = 520,
  initialSort,
  noun = ["row", "rows"],
  theme,
  locale = "en",
  className,
}: DataTableProps<T>) {
  const id = useId();
  const [sort, setSort] = useState<{ key: string; dir: SortDirection } | null>(initialSort ?? null);
  const [page, setPage] = useState(0);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [liveMessage, setLiveMessage] = useState("");
  const headerCheckbox = useRef<HTMLInputElement>(null);
  const [tableRef, isNarrow] = useNarrow(680);
  const visibleColumns = isNarrow ? columns.filter((column) => !column.narrowHide) : columns;
  const isFa = locale === "fa";

  const sortedRows = useMemo(() => {
    if (!sort) return data;
    const column = columns.find((item) => item.key === sort.key);
    if (!column?.sortValue) return data;
    const multiplier = sort.dir === "asc" ? 1 : -1;

    return data
      .map((row, index) => ({ row, index, value: column.sortValue!(row) }))
      .sort((a, b) => {
        const order =
          typeof a.value === "number" && typeof b.value === "number"
            ? a.value - b.value
            : String(a.value).localeCompare(String(b.value), undefined, { numeric: true });
        return order * multiplier || a.index - b.index;
      })
      .map(({ row }) => row);
  }, [columns, data, sort]);

  const pageCount = Math.max(1, Math.ceil(sortedRows.length / pageSize));
  const currentPage = Math.min(page, pageCount - 1);
  const pageRows = sortedRows.slice(currentPage * pageSize, currentPage * pageSize + pageSize);
  const pageIds = pageRows.map(getRowId);
  const selectedOnPage = pageIds.filter((rowId) => selectedIds.has(rowId)).length;
  const allOnPage = pageIds.length > 0 && selectedOnPage === pageIds.length;
  const someOnPage = selectedOnPage > 0 && !allOnPage;

  useLayoutEffect(() => {
    if (headerCheckbox.current) headerCheckbox.current.indeterminate = someOnPage;
  }, [someOnPage]);

  const updateSort = (column: DataTableColumn<T>) => {
    if (!column.sortValue) return;
    const firstDirection: SortDirection = column.numeric ? "desc" : "asc";
    let next: { key: string; dir: SortDirection } | null;
    if (!sort || sort.key !== column.key) {
      next = { key: column.key, dir: firstDirection };
    } else if (sort.dir === firstDirection) {
      next = { key: column.key, dir: column.numeric ? "asc" : "desc" };
    } else {
      next = null;
    }
    setSort(next);
    setLiveMessage(
      next
        ? `${isFa ? "مرتب‌سازی بر اساس" : "Sorted by"} ${column.header}, ${next.dir}`
        : isFa
          ? "مرتب‌سازی پاک شد"
          : "Sorting cleared"
    );
  };

  const toggleRow = (rowId: string) => {
    setSelectedIds((previous) => {
      const next = new Set(previous);
      if (next.has(rowId)) next.delete(rowId);
      else next.add(rowId);
      setLiveMessage(`${next.size} ${next.size === 1 ? noun[0] : noun[1]} ${isFa ? "انتخاب شد" : "selected"}`);
      return next;
    });
  };

  const toggleCurrentPage = () => {
    setSelectedIds((previous) => {
      const next = new Set(previous);
      if (allOnPage) pageIds.forEach((rowId) => next.delete(rowId));
      else pageIds.forEach((rowId) => next.add(rowId));
      setLiveMessage(`${next.size} ${next.size === 1 ? noun[0] : noun[1]} ${isFa ? "انتخاب شد" : "selected"}`);
      return next;
    });
  };

  const clearSelection = () => {
    setSelectedIds(new Set());
    setLiveMessage(isFa ? "انتخاب پاک شد" : "Selection cleared");
  };

  const selectAll = () => {
    setSelectedIds(new Set(sortedRows.map(getRowId)));
    setLiveMessage(
      `${isFa ? "همه" : "All"} ${sortedRows.length} ${noun[1]} ${isFa ? "انتخاب شدند" : "selected"}`
    );
  };

  const totalSelected = selectedIds.size;
  const columnCount = visibleColumns.length + (selectable ? 1 : 0);
  const firstRow = sortedRows.length ? currentPage * pageSize + 1 : 0;
  const lastRow = Math.min(sortedRows.length, currentPage * pageSize + pageSize);
  const pageButtons = useMemo(() => {
    const pages: Array<number | "…"> = [];
    for (let index = 0; index < pageCount; index += 1) {
      if (index === 0 || index === pageCount - 1 || Math.abs(index - currentPage) <= 1) {
        pages.push(index);
      } else if (pages[pages.length - 1] !== "…") {
        pages.push("…");
      }
    }
    return pages;
  }, [currentPage, pageCount]);

  return (
    <div
      className={`az-data-table${className ? ` ${className}` : ""}`}
      data-theme={theme}
      onKeyDown={(event) => {
        if (event.key === "Escape" && totalSelected > 0) clearSelection();
      }}
    >
      <style>{styles}</style>
      <div className="az-data-table-card" ref={tableRef}>
        <div
          className="az-data-table-scroll"
          style={{ maxHeight }}
          tabIndex={0}
          role="region"
          aria-label={isFa ? `${caption}، جدول قابل پیمایش` : `${caption}, scrollable table`}
        >
          <table className="az-data-table-grid" aria-busy={loading} aria-rowcount={sortedRows.length + 1}>
            <caption className="az-data-table-sr">{caption}</caption>
            <thead>
              <tr>
                {selectable && (
                  <th scope="col" className="az-data-table-check-column">
                    <label className="az-data-table-hit">
                      <input
                        ref={headerCheckbox}
                        type="checkbox"
                        checked={allOnPage}
                        onChange={toggleCurrentPage}
                        disabled={loading || pageRows.length === 0}
                        aria-label={isFa ? "انتخاب همه ردیف‌های این صفحه" : `Select all ${noun[1]} on this page`}
                      />
                    </label>
                  </th>
                )}
                {visibleColumns.map((column) => {
                  const active = sort?.key === column.key;
                  const ariaSort = column.sortValue
                    ? active
                      ? sort.dir === "asc"
                        ? "ascending"
                        : "descending"
                      : "none"
                    : undefined;

                  return (
                    <th
                      key={column.key}
                      scope="col"
                      style={column.width ? { width: column.width } : undefined}
                      data-align={column.align ?? "left"}
                      data-hide-narrow={column.narrowHide || undefined}
                      aria-sort={ariaSort}
                    >
                      {column.sortValue ? (
                        <button
                          type="button"
                          className="az-data-table-sort"
                          onClick={() => updateSort(column)}
                          disabled={loading}
                        >
                          <span>{column.header}</span>
                          <span aria-hidden="true">{active ? (sort.dir === "asc" ? "↑" : "↓") : "↕"}</span>
                        </button>
                      ) : (
                        column.header
                      )}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: Math.min(pageSize, 6) }, (_, rowIndex) => (
                  <tr key={`loading-${rowIndex}`} aria-hidden="true">
                    {selectable && <td className="az-data-table-check-column"><span className="az-data-table-skeleton" /></td>}
                    {visibleColumns.map((column) => (
                      <td key={column.key} data-hide-narrow={column.narrowHide || undefined}>
                        <span className="az-data-table-skeleton" />
                      </td>
                    ))}
                  </tr>
                ))
              ) : (
                pageRows.map((row, rowIndex) => {
                  const rowId = getRowId(row);
                  const selected = selectedIds.has(rowId);
                  return (
                    <tr
                      key={rowId}
                      data-selected={selected || undefined}
                      aria-selected={selectable ? selected : undefined}
                      aria-rowindex={currentPage * pageSize + rowIndex + 2}
                    >
                      {selectable && (
                        <td className="az-data-table-check-column">
                          <label className="az-data-table-hit">
                            <input
                              type="checkbox"
                              checked={selected}
                              onChange={() => toggleRow(rowId)}
                              aria-label={
                                isFa
                                  ? `انتخاب ردیف ${currentPage * pageSize + rowIndex + 1}`
                                  : `Select row ${currentPage * pageSize + rowIndex + 1}`
                              }
                            />
                          </label>
                        </td>
                      )}
                      {visibleColumns.map((column) => (
                        <td
                          key={column.key}
                          data-align={column.align ?? "left"}
                          data-numeric={column.numeric || undefined}
                          data-hide-narrow={column.narrowHide || undefined}
                        >
                          {column.render
                            ? column.render(row)
                            : String((row as Record<string, unknown>)[column.key] ?? "")}
                        </td>
                      ))}
                    </tr>
                  );
                })
              )}
              {!loading && pageRows.length === 0 && (
                <tr>
                  <td className="az-data-table-empty" colSpan={columnCount}>
                    {empty ?? (isFa ? "رکوردی برای نمایش وجود ندارد." : "No results to display.")}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="az-data-table-footer">
          <span aria-live="off">
            {loading
              ? isFa
                ? "در حال بارگذاری…"
                : "Loading…"
              : sortedRows.length
                ? isFa
                  ? `نمایش ${firstRow} تا ${lastRow} از ${sortedRows.length}`
                  : `Showing ${firstRow}–${lastRow} of ${sortedRows.length}`
                : isFa
                  ? "۰ نتیجه"
                  : "0 results"}
          </span>
          <nav className="az-data-table-pager" aria-label={isFa ? "صفحه‌بندی" : "Pagination"}>
            <button
              type="button"
              onClick={() => setPage(currentPage - 1)}
              disabled={loading || currentPage === 0}
              aria-label={isFa ? "صفحه قبل" : "Previous page"}
            >
              ‹
            </button>
            <span className="az-data-table-page-numbers">
              {pageButtons.map((pageNumber, index) =>
                pageNumber === "…" ? (
                  <span key={`ellipsis-${index}`} aria-hidden="true">…</span>
                ) : (
                  <button
                    key={pageNumber}
                    type="button"
                    data-active={pageNumber === currentPage || undefined}
                    aria-current={pageNumber === currentPage ? "page" : undefined}
                    aria-label={isFa ? `صفحه ${pageNumber + 1}` : `Page ${pageNumber + 1}`}
                    disabled={loading}
                    onClick={() => setPage(pageNumber)}
                  >
                    {pageNumber + 1}
                  </button>
                )
              )}
            </span>
            <span className="az-data-table-page-of">
              {isFa ? `${currentPage + 1} از ${pageCount}` : `Page ${currentPage + 1} of ${pageCount}`}
            </span>
            <button
              type="button"
              onClick={() => setPage(currentPage + 1)}
              disabled={loading || currentPage >= pageCount - 1}
              aria-label={isFa ? "صفحه بعد" : "Next page"}
            >
              ›
            </button>
          </nav>
        </div>

        {bulkActions && (
          <div
            className="az-data-table-bulk"
            data-open={totalSelected > 0 || undefined}
            role="region"
            aria-label={isFa ? "عملیات گروهی" : "Bulk actions"}
            aria-hidden={totalSelected === 0}
          >
            <span>{isFa ? `${totalSelected} انتخاب‌شده` : `${totalSelected} selected`}</span>
            {allOnPage && totalSelected < sortedRows.length && (
              <button type="button" className="az-data-table-select-all" onClick={selectAll}>
                {isFa ? `انتخاب همه ${sortedRows.length}` : `Select all ${sortedRows.length}`}
              </button>
            )}
            {bulkActions({ ids: [...selectedIds], clear: clearSelection })}
            <button type="button" onClick={clearSelection} aria-label={isFa ? "پاک کردن انتخاب" : "Clear selection"}>
              ×
            </button>
          </div>
        )}
      </div>
      <span className="az-data-table-sr" role="status" aria-live="polite" id={`${id}-live`}>
        {liveMessage}
      </span>
    </div>
  );
}

const styles = `
.az-data-table {
  --table-bg: var(--surface);
  --table-head: var(--surface-elevated);
  --table-fg: var(--foreground);
  --table-muted: var(--muted-foreground);
  --table-border: var(--border);
  --table-border-strong: var(--border-strong);
  --table-hover: color-mix(in srgb, var(--surface-elevated) 64%, transparent);
  --table-selected: color-mix(in srgb, var(--primary) 12%, var(--surface));
  --table-accent: var(--primary);
  --table-accent-foreground: var(--primary-foreground);
  --table-skeleton: color-mix(in srgb, var(--foreground) 10%, transparent);
  min-width: 0;
  color: var(--table-fg);
  font: 400 0.875rem/1.35 var(--font-sans, ui-sans-serif, sans-serif);
}
.az-data-table, .az-data-table * { box-sizing: border-box; }
.az-data-table-card { position: relative; min-width: 0; overflow: hidden; border: 1px solid var(--table-border); border-radius: 0.75rem; background: var(--table-bg); box-shadow: var(--az-shadow-menu); container-type: inline-size; }
.az-data-table-scroll { overflow: auto; overscroll-behavior: contain; }
.az-data-table-scroll:focus-visible { outline: 2px solid var(--accent-primary); outline-offset: -2px; }
.az-data-table-grid { width: 100%; min-width: 38rem; border-collapse: separate; border-spacing: 0; table-layout: fixed; }
.az-data-table-grid th { position: sticky; inset-block-start: 0; z-index: 1; padding: 0.625rem 0.75rem; border-block-end: 1px solid var(--table-border); background: var(--table-head); color: var(--table-muted); font-size: 0.6875rem; font-weight: 600; text-align: start; white-space: nowrap; }
.az-data-table-grid th[data-align="right"], .az-data-table-grid td[data-align="right"] { text-align: end; }
.az-data-table-grid th[data-align="center"], .az-data-table-grid td[data-align="center"] { text-align: center; }
.az-data-table-grid td { height: 3.25rem; padding: 0.5rem 0.75rem; overflow: hidden; border-block-end: 1px solid var(--table-border); color: var(--table-fg); text-overflow: ellipsis; white-space: nowrap; }
.az-data-table-grid tr:last-child td { border-block-end: 0; }
.az-data-table-grid tr[data-selected] td { background: var(--table-selected); }
.az-data-table-grid td[data-numeric] { font-variant-numeric: tabular-nums; }
.az-data-table-grid tbody tr:hover td { background: var(--table-hover); }
.az-data-table-check-column { width: 2.75rem; padding-inline: 0.25rem !important; text-align: center !important; }
.az-data-table-hit { display: grid; min-width: 2.75rem; min-height: 2.75rem; place-items: center; cursor: pointer; }
.az-data-table input[type="checkbox"] { width: 1rem; height: 1rem; accent-color: var(--table-accent); }
.az-data-table input[type="checkbox"]:focus-visible { outline: 2px solid var(--accent-primary); outline-offset: 3px; }
.az-data-table-sort { display: inline-flex; min-height: 2rem; align-items: center; gap: 0.375rem; padding: 0.125rem 0.25rem; border-radius: 0.375rem; background: transparent; color: inherit; cursor: pointer; font: inherit; }
.az-data-table-sort:hover:not(:disabled) { background: var(--table-hover); color: var(--table-fg); }
.az-data-table-sort:focus-visible, .az-data-table-pager button:focus-visible, .az-data-table-bulk button:focus-visible { outline: 2px solid var(--accent-primary); outline-offset: 2px; }
.az-data-table-sort:disabled { cursor: default; opacity: 0.55; }
.az-data-table-skeleton { display: block; width: min(70%, 10rem); height: 0.75rem; border-radius: 999px; background: var(--table-skeleton); }
.az-data-table-empty { height: 8rem; color: var(--table-muted) !important; text-align: center; }
.az-data-table-footer { display: flex; min-height: 3.25rem; align-items: center; justify-content: space-between; gap: 0.75rem; padding: 0.5rem 0.75rem; border-block-start: 1px solid var(--table-border); color: var(--table-muted); font-size: 0.75rem; font-variant-numeric: tabular-nums; }
.az-data-table-pager, .az-data-table-page-numbers { display: flex; align-items: center; gap: 0.25rem; }
.az-data-table-pager button { display: grid; min-width: 2rem; min-height: 2rem; place-items: center; padding-inline: 0.375rem; border-radius: 0.375rem; background: transparent; color: var(--table-muted); cursor: pointer; }
.az-data-table-pager button:hover:not(:disabled):not([data-active]) { background: var(--table-hover); color: var(--table-fg); }
.az-data-table-pager button[data-active] { background: var(--table-accent); color: var(--table-accent-foreground); }
.az-data-table-pager button:disabled { cursor: default; opacity: 0.45; }
.az-data-table-page-of { padding-inline: 0.375rem; white-space: nowrap; }
.az-data-table-bulk { position: absolute; inset-block-end: 4.5rem; inset-inline-start: 50%; z-index: 2; display: flex; max-width: calc(100% - 1.5rem); min-height: 2.75rem; align-items: center; gap: 0.5rem; padding: 0.375rem 0.5rem 0.375rem 0.75rem; border: 1px solid var(--table-border-strong); border-radius: 0.75rem; background: var(--popover); color: var(--popover-foreground); box-shadow: var(--az-shadow-menu); opacity: 0; pointer-events: none; transform: translate(-50%, 0.75rem); transition: opacity 160ms ease, transform 160ms ease, visibility 160ms ease; visibility: hidden; }
.az-data-table-bulk[data-open] { opacity: 1; pointer-events: auto; transform: translate(-50%, 0); visibility: visible; }
.az-data-table-bulk button { min-height: 2rem; padding-inline: 0.5rem; border-radius: 0.375rem; background: var(--surface-elevated); color: inherit; cursor: pointer; }
.az-data-table-bulk .az-data-table-select-all { background: transparent; color: var(--primary); text-decoration: underline; text-underline-offset: 2px; }
.az-data-table-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
@container (max-width: 680px) {
  .az-data-table-grid { min-width: 0; }
  [data-hide-narrow] { display: none; }
  .az-data-table-grid td, .az-data-table-grid th { padding-inline: 0.5rem; }
  .az-data-table-page-numbers { display: none; }
}
@media (max-width: 480px) { .az-data-table-page-of { display: none; } }
@media (prefers-reduced-motion: reduce) { .az-data-table *, .az-data-table *::before, .az-data-table *::after { transition-duration: 1ms !important; animation: none !important; } }
@media (prefers-contrast: more) { .az-data-table-card { border-color: var(--table-border-strong); } }
`;

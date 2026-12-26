import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type ColumnOrderState,
  type ColumnSizingState,
  type Row,
  type SortingState,
  type VisibilityState,
} from "@tanstack/react-table";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { loadJSON, removeKey, saveJSON } from "./persist";

export interface PersistedTableState {
  sorting?: SortingState;
  columnVisibility?: VisibilityState;
  columnSizing?: ColumnSizingState;
  columnOrder?: ColumnOrderState;
  layoutVersion?: number;
}

export interface DataTableProps<T> {
  data: T[];
  columns: ColumnDef<T, unknown>[];
  /** Stable row id (defaults to index). */
  getRowId?: (row: T, index: number) => string;
  /** Free-text filter across all columns. */
  globalFilter?: string;
  /** Render expandable detail for a row; when provided, an expander column is shown. */
  renderDetail?: (row: T) => ReactNode;
  /** Initial column visibility. */
  initialVisibility?: VisibilityState;
  initialColumnOrder?: ColumnOrderState;
  /** Layout schema version persisted in the envelope; layouts below this version run upgradeLayout once. */
  layoutVersion?: number;
  /** Stable function upgrading an older persisted layout envelope. */
  upgradeLayout?: (saved: PersistedTableState) => Partial<PersistedTableState>;
  /** Friendly column labels for the Columns menu and reorder announcements (for JSX headers). */
  columnLabels?: Record<string, string>;
  emptyLabel?: string;
  /** localStorage key: when set, sorting/visibility/sizing persist across mounts and reloads. */
  persistKey?: string;
  /** Bump this number to reset sorting/visibility/sizing to defaults and clear persistence. */
  resetNonce?: number;
  /** Row id to highlight + scroll into view (e.g. when arriving from a deep link). */
  highlightId?: string;
  /**
   * Controlled sorting. When provided (with onSortingChange), the table does NOT sort client-side —
   * the parent owns the sort and maps it to its query (server-driven sort over the whole dataset).
   */
  sorting?: SortingState;
  onSortingChange?: (next: SortingState) => void;
  /** With controlled sorting, skip the client sorted-row model (rows arrive pre-sorted). */
  manualSorting?: boolean;
  /** Extra class(es) per row, e.g. selected/unidentifiable decorations. Kept out of the core. */
  rowClassName?: (row: T) => string | undefined;
  /** Show column visibility, reorder, and resize controls. */
  showColumnControls?: boolean;
  /** Accessible name for the keyboard-scrollable table region. */
  label?: string;
  density?: "comfortable" | "compact";
  expanded?: Record<string, boolean>;
  onExpandedChange?: (next: Record<string, boolean>) => void;
  singleExpansion?: boolean;
  detailIdPrefix?: string;
}

/**
 * A cell whose content is kept to a single line; long text is ellipsised and a tooltip with the
 * full text is shown ONLY when it is actually truncated (so untruncated cells get no noisy tooltip).
 */
function TruncatedCell({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [title, setTitle] = useState<string | undefined>(undefined);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const truncated = el.scrollWidth > el.clientWidth;
    const next = truncated ? el.textContent || undefined : undefined;
    setTitle((prev) => (prev === next ? prev : next));
  });
  return (
    <div ref={ref} className="datatable-cell" title={title}>
      {children}
    </div>
  );
}

/**
 * Reusable headless data table (TanStack Table v8). Sorting, global filtering, column show/hide,
 * column resizing, single-line truncated cells (tooltip when clipped), and optional expandable
 * detail rows. Styling reuses the app's hand-written CSS (`table.jobs`).
 */
export function DataTable<T>({
  data,
  columns,
  getRowId,
  globalFilter,
  renderDetail,
  initialVisibility,
  initialColumnOrder,
  layoutVersion,
  upgradeLayout,
  columnLabels,
  emptyLabel = "Nothing to show.",
  persistKey,
  resetNonce,
  highlightId,
  sorting: sortingProp,
  onSortingChange,
  manualSorting,
  rowClassName,
  showColumnControls = true,
  label = "Data table",
  density = "comfortable",
  expanded: expandedProp,
  onExpandedChange,
  singleExpansion = false,
  detailIdPrefix = "datatable-detail",
}: DataTableProps<T>) {
  const { persisted, layoutMigrated } = useMemo<{ persisted: PersistedTableState; layoutMigrated: boolean }>(() => {
    const saved = persistKey ? loadJSON<PersistedTableState>(persistKey, {}) : {};
    if (layoutVersion !== undefined && Object.keys(saved).length > 0 && (saved.layoutVersion ?? 1) < layoutVersion) {
      return {
        persisted: { ...saved, ...(upgradeLayout ? upgradeLayout(saved) : {}), layoutVersion },
        layoutMigrated: true,
      };
    }
    return { persisted: saved, layoutMigrated: false };
  }, [persistKey, layoutVersion, upgradeLayout]);
  const controlledSorting = sortingProp !== undefined;
  const [internalSorting, setInternalSorting] = useState<SortingState>(persisted.sorting ?? []);
  const sorting = controlledSorting ? sortingProp : internalSorting;
  const handleSortingChange = (updater: SortingState | ((old: SortingState) => SortingState)) => {
    const next = typeof updater === "function" ? updater(sorting) : updater;
    if (controlledSorting) onSortingChange?.(next);
    else setInternalSorting(next);
  };
  const [columnVisibility, setColumnVisibility] = useState<VisibilityState>(
    persisted.columnVisibility ?? initialVisibility ?? {},
  );
  const [columnSizing, setColumnSizing] = useState<ColumnSizingState>(persisted.columnSizing ?? {});
  const [columnOrder, setColumnOrder] = useState<ColumnOrderState>(persisted.columnOrder ?? initialColumnOrder ?? []);
  const [internalExpanded, setInternalExpanded] = useState<Record<string, boolean>>({});
  const expanded = expandedProp ?? internalExpanded;
  const [showColumns, setShowColumns] = useState(false);
  const [columnAnnouncement, setColumnAnnouncement] = useState("");
  const [columnFocusRequest, setColumnFocusRequest] = useState<{ id: string; direction: -1 | 1 } | null>(null);
  const columnMenuRef = useRef<HTMLDivElement>(null);
  const colsToggleRef = useRef<HTMLButtonElement>(null);
  // Header drag-to-reorder: id of the column currently being dragged.
  const [draggingCol, setDraggingCol] = useState<string | null>(null);

  // Persist table layout only on GENUINE CHANGES (best-effort; #522). The mount run adopts the
  // restored envelope as the baseline WITHOUT writing it back: storage already holds it, and a
  // stale/duplicate instance mounting with empty state must never clobber the saved layout - a
  // write happens only when the state actually diverges from the last adopted/written one.
  // Sorting is only persisted when the table owns it; under controlled sorting the parent (its
  // query) is the source of truth.
  const lastSavedLayout = useRef<string | null>(null);
  useEffect(() => {
    if (!persistKey) return;
    const envelope: PersistedTableState = {
      sorting: controlledSorting ? persisted.sorting : internalSorting,
      columnVisibility,
      columnSizing,
      columnOrder,
      ...(layoutVersion !== undefined ? { layoutVersion } : {}),
    };
    const serialized = JSON.stringify(envelope);
    if (lastSavedLayout.current === null) {
      lastSavedLayout.current = serialized;
      if (layoutMigrated) saveJSON(persistKey, envelope);
      return;
    }
    if (lastSavedLayout.current === serialized) return;
    lastSavedLayout.current = serialized;
    saveJSON(persistKey, envelope);
  }, [
    persistKey,
    controlledSorting,
    persisted.sorting,
    internalSorting,
    columnVisibility,
    columnSizing,
    columnOrder,
    layoutVersion,
    layoutMigrated,
  ]);

  // Reset to factory defaults when the parent bumps resetNonce to a NEW value. The guard compares
  // values (not a "skip the first run" boolean): under React StrictMode every mount double-invokes
  // the effects with refs preserved, so a boolean guard lets the reset fire on the second pass and
  // wipe the just-restored layout (#522 root cause - dev-only, invisible without StrictMode).
  const lastResetNonce = useRef(resetNonce);
  useEffect(() => {
    if (lastResetNonce.current === resetNonce) return;
    lastResetNonce.current = resetNonce;
    setInternalSorting([]);
    setColumnVisibility(initialVisibility ?? {});
    setColumnSizing({});
    setColumnOrder(initialColumnOrder ?? []);
    if (persistKey) removeKey(persistKey);
  }, [resetNonce]);

  const table = useReactTable<T>({
    data,
    columns,
    state: { sorting, columnVisibility, columnSizing, columnOrder, globalFilter: globalFilter ?? "" },
    onSortingChange: handleSortingChange,
    onColumnVisibilityChange: setColumnVisibility,
    onColumnSizingChange: setColumnSizing,
    onColumnOrderChange: setColumnOrder,
    getRowId,
    columnResizeMode: "onChange",
    enableColumnResizing: showColumnControls,
    manualSorting: manualSorting ?? false,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
  });

  // Drag a header onto another to reorder columns (persisted). Order defaults to the leaf columns.
  const reorderColumn = (fromId: string, toId: string, placement: "before" | "after" = "before") => {
    if (fromId === toId) return;
    setColumnOrder((prev) => {
      const current = prev.length ? [...prev] : table.getAllLeafColumns().map((c) => c.id);
      const from = current.indexOf(fromId);
      if (from < 0 || current.indexOf(toId) < 0) return current;
      current.splice(from, 1);
      const to = current.indexOf(toId) + (placement === "after" ? 1 : 0);
      current.splice(to, 0, fromId);
      return current;
    });
  };

  const moveColumn = (id: string, direction: -1 | 1) => {
    const visible = table.getVisibleLeafColumns().map((column) => column.id);
    const index = visible.indexOf(id);
    const targetIndex = index + direction;
    if (index < 0 || targetIndex < 0 || targetIndex >= visible.length) return;
    reorderColumn(id, visible[targetIndex], direction === 1 ? "after" : "before");
    const focusDirection = targetIndex === 0 ? 1 : targetIndex === visible.length - 1 ? -1 : direction;
    setColumnFocusRequest({ id, direction: focusDirection });
    const column = table.getAllLeafColumns().find((item) => item.id === id);
    const label = columnLabels?.[id] ?? (typeof column?.columnDef.header === "string" ? column.columnDef.header : id);
    setColumnAnnouncement(`${label} moved to position ${targetIndex + 1} of ${visible.length}`);
  };

  useEffect(() => {
    if (!columnFocusRequest) return;
    const button = columnMenuRef.current?.querySelector<HTMLButtonElement>(
      `[data-move-id="${columnFocusRequest.id}"][data-direction="${columnFocusRequest.direction}"]`,
    );
    button?.focus({ preventScroll: true });
    setColumnFocusRequest(null);
  }, [columnFocusRequest, columnOrder]);

  useEffect(() => {
    if (!showColumns) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setShowColumns(false);
      colsToggleRef.current?.focus({ preventScroll: true });
    }
    function onMouseDown(event: MouseEvent) {
      const target = event.target as Node;
      if (columnMenuRef.current?.contains(target) || colsToggleRef.current?.contains(target)) return;
      setShowColumns(false);
    }
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [showColumns]);

  const toggle = (id: string) => {
    const next = singleExpansion
      ? (expanded[id] ? {} : { [id]: true })
      : { ...expanded, [id]: !expanded[id] };
    if (expandedProp !== undefined) onExpandedChange?.(next);
    else setInternalExpanded(next);
  };
  const leafCount = table.getVisibleLeafColumns().length + (renderDetail ? 1 : 0);
  const rows = table.getRowModel().rows;

  return (
    <div className="datatable" data-density={density}>
      {showColumnControls && (
        <div className="datatable-toolbar">
          <button
            ref={colsToggleRef}
            type="button"
            className="datatable-cols-toggle"
            aria-expanded={showColumns}
            onClick={() => setShowColumns((v) => !v)}
          >
            Columns
          </button>
          {showColumns && (
            <div className="datatable-cols-menu" role="dialog" aria-label="Configure columns" ref={columnMenuRef}>
              {table.getAllLeafColumns().map((column) => {
                const label = columnLabels?.[column.id] ?? (typeof column.columnDef.header === "string" ? column.columnDef.header : column.id);
                const visible = table.getVisibleLeafColumns();
                const index = visible.findIndex((item) => item.id === column.id);
                return (
                  <div key={column.id} className="datatable-col-option">
                    <label>
                      <input
                        type="checkbox"
                        checked={column.getIsVisible()}
                        disabled={!column.getCanHide()}
                        onChange={column.getToggleVisibilityHandler()}
                      />
                      {label}
                    </label>
                    {column.getIsVisible() && column.getCanHide() && (
                      <span className="datatable-col-move">
                        <button
                          type="button"
                          data-move-id={column.id}
                          data-direction={-1}
                          aria-label={`Move ${label} left`}
                          disabled={index <= 0}
                          onClick={() => moveColumn(column.id, -1)}
                        >
                          ←
                        </button>
                        <button
                          type="button"
                          data-move-id={column.id}
                          data-direction={1}
                          aria-label={`Move ${label} right`}
                          disabled={index === visible.length - 1}
                          onClick={() => moveColumn(column.id, 1)}
                        >
                          →
                        </button>
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
      <span className="visually-hidden" role="status">{columnAnnouncement}</span>

      <div className="datatable-scroll" role="region" aria-label={label} tabIndex={0}>
        <table
          className="jobs datatable-table"
          style={density === "compact"
            ? { width: "100%", minWidth: table.getTotalSize() }
            : { width: table.getTotalSize() }}
        >
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {renderDetail && <th className="datatable-expander-col" aria-label="Expand" />}
                {group.headers.map((header) => {
                  const canSort = header.column.getCanSort();
                  const sorted = header.column.getIsSorted();
                  const headerLabel = typeof header.column.columnDef.header === "string"
                    ? header.column.columnDef.header
                    : header.column.id;
                  return (
                    <th
                      key={header.id}
                      data-column={header.column.id}
                      style={{ width: header.getSize() }}
                      className={
                        [
                          canSort ? "datatable-sortable" : "",
                          header.column.id === "select" ? "datatable-select-col" : "",
                          draggingCol && draggingCol !== header.column.id
                            ? "datatable-drop-target"
                            : "",
                        ]
                          .filter(Boolean)
                          .join(" ") || undefined
                      }
                      aria-sort={
                        sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : undefined
                      }
                      onDragOver={(e) => {
                        if (draggingCol && draggingCol !== header.column.id && header.column.getCanHide()) e.preventDefault();
                      }}
                      onDrop={(e) => {
                        e.preventDefault();
                        if (draggingCol && header.column.getCanHide()) reorderColumn(draggingCol, header.column.id);
                        setDraggingCol(null);
                      }}
                    >
                      <span className="datatable-th-content">
                        {showColumnControls && header.column.getCanHide() && header.column.id !== "select" && (
                          <button
                            type="button"
                            className="datatable-drag-handle"
                            aria-label={`Drag to reorder ${headerLabel}`}
                            tabIndex={-1}
                            draggable
                            onDragStart={(e) => {
                              setDraggingCol(header.column.id);
                              e.dataTransfer.effectAllowed = "move";
                            }}
                            onDragEnd={() => setDraggingCol(null)}
                          />
                        )}
                        {canSort ? (
                          <button
                            type="button"
                            className="datatable-sort-button"
                            aria-description="Sortable"
                            onClick={header.column.getToggleSortingHandler()}
                          >
                            {flexRender(header.column.columnDef.header, header.getContext())}
                            <span className="datatable-sort-ind" aria-hidden="true">
                              {sorted === "asc" ? " ↑" : sorted === "desc" ? " ↓" : ""}
                            </span>
                          </button>
                        ) : (
                          <span className="datatable-th-label">
                            {flexRender(header.column.columnDef.header, header.getContext())}
                          </span>
                        )}
                      </span>
                      {header.column.getCanResize() && header.column.id !== "select" && (
                        <span
                          role="separator"
                          aria-orientation="vertical"
                          className={`datatable-resizer${
                            header.column.getIsResizing() ? " is-resizing" : ""
                          }`}
                          onMouseDown={header.getResizeHandler()}
                          onTouchStart={header.getResizeHandler()}
                          onClick={(e) => e.stopPropagation()}
                        />
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr>
                <td colSpan={leafCount} className="empty">
                  {emptyLabel}
                </td>
              </tr>
            )}
            {rows.map((row: Row<T>) => {
              const isOpen = !!expanded[row.id];
              return (
                <FragmentRow
                  key={row.id}
                  row={row}
                  isOpen={isOpen}
                  highlight={highlightId === row.id}
                  extraClassName={rowClassName?.(row.original)}
                  onToggle={renderDetail ? () => toggle(row.id) : undefined}
                  detailColSpan={leafCount}
                  detailId={`${detailIdPrefix}-${row.id}`}
                  renderDetail={renderDetail}
                />
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function FragmentRow<T>({
  row,
  isOpen,
  highlight,
  extraClassName,
  onToggle,
  detailColSpan,
  detailId,
  renderDetail,
}: {
  row: Row<T>;
  isOpen: boolean;
  highlight?: boolean;
  extraClassName?: string;
  onToggle?: () => void;
  detailColSpan: number;
  detailId: string;
  renderDetail?: (row: T) => ReactNode;
}) {
  const rowRef = useRef<HTMLTableRowElement>(null);
  useEffect(() => {
    if (highlight) rowRef.current?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [highlight]);
  const cls = [highlight ? "datatable-row-highlight" : "", extraClassName ?? ""]
    .filter(Boolean)
    .join(" ");
  return (
    <>
      <tr ref={rowRef} className={cls || undefined}>
        {onToggle && (
          <td className="datatable-expander-col">
            <button
              type="button"
              className="datatable-expander"
              aria-expanded={isOpen}
              aria-controls={detailId}
              aria-label={isOpen ? "Collapse details" : "Expand details"}
              onClick={(e) => {
                e.stopPropagation();
                onToggle();
              }}
            >
              {isOpen ? "▾" : "▸"}
            </button>
          </td>
        )}
        {row.getVisibleCells().map((cell) => (
          <td
            key={cell.id}
            className={cell.column.id === "select" ? "datatable-select-col" : undefined}
            style={{ width: cell.column.getSize() }}
          >
            {cell.column.id === "select" || (cell.column.id === "name" && (cell.row.original as { status?: string }).status === "failed")
              ? flexRender(cell.column.columnDef.cell, cell.getContext())
              : <TruncatedCell>{flexRender(cell.column.columnDef.cell, cell.getContext())}</TruncatedCell>}
          </td>
        ))}
      </tr>
      {renderDetail && isOpen && (
        <tr className="datatable-detail-row" id={detailId}>
          <td colSpan={detailColSpan}>{renderDetail(row.original)}</td>
        </tr>
      )}
    </>
  );
}

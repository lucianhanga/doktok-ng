import { fireEvent, render, screen, within } from "@testing-library/react";
import { StrictMode, useState } from "react";
import { afterEach, expect, test } from "vitest";
import type { ColumnDef, SortingState } from "@tanstack/react-table";

import { DataTable } from "./DataTable";

// Reproduction for #522: column resize/order/visibility must survive an unmount+remount
// (the Documents list unmounts on every tab switch and remounts after the fetch).
type Row = { id: string; name: string; size: number };

const DATA: Row[] = [
  { id: "r1", name: "alpha", size: 1 },
  { id: "r2", name: "beta", size: 2 },
];

const COLS: ColumnDef<Row>[] = [
  { accessorKey: "name", header: "Name" },
  { accessorKey: "size", header: "Size" },
];

const KEY = "test-table-persist";

afterEach(() => localStorage.clear());

function mount() {
  return render(
    <DataTable<Row> data={DATA} columns={COLS} getRowId={(r) => r.id} persistKey={KEY} />,
  );
}

function nameHeader() {
  return screen.getByRole("columnheader", { name: /Name/ });
}

test("column sizing survives an unmount+remount (#522)", () => {
  const first = mount();
  const before = nameHeader().style.width;
  // Drag the Name column's resizer 80px to the right.
  const resizer = within(nameHeader()).getByRole("separator");
  fireEvent.mouseDown(resizer, { clientX: 100 });
  fireEvent.mouseMove(document, { clientX: 180 });
  fireEvent.mouseUp(document);
  const widened = nameHeader().style.width;
  expect(widened).not.toBe(before);
  // The save effect persisted it.
  const saved = JSON.parse(localStorage.getItem(KEY) ?? "{}");
  expect(saved.columnSizing?.name).toBeGreaterThan(0);

  first.unmount();
  mount();
  expect(nameHeader().style.width).toBe(widened);
});

test("column visibility survives an unmount+remount (#522)", () => {
  const first = mount();
  fireEvent.click(screen.getByRole("button", { name: "Columns" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Size" }));
  expect(screen.queryByRole("columnheader", { name: /Size/ })).not.toBeInTheDocument();
  first.unmount();

  mount();
  expect(screen.queryByRole("columnheader", { name: /Size/ })).not.toBeInTheDocument();
});

test("column order survives an unmount+remount (#522)", () => {
  const first = mount();
  // Drag "Size" onto "Name" to reorder. jsdom has no DataTransfer: stub it on the event init
  // (browsers always provide one; the app code is correct as-is).
  const dt = { effectAllowed: "", dropEffect: "" };
  const sizeLabel = within(screen.getByRole("columnheader", { name: /Size/ })).getByRole("button", { name: "Drag to reorder Size" });
  fireEvent.dragStart(sizeLabel, { dataTransfer: dt });
  fireEvent.drop(nameHeader(), { dataTransfer: dt });
  fireEvent.dragEnd(sizeLabel, { dataTransfer: dt });
  let headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
  expect(headers[0]).toMatch(/Size/);
  first.unmount();

  mount();
  headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
  expect(headers[0]).toMatch(/Size/);
});

test("round-trip with the DocumentsPanel prop shape: controlled sorting, initialVisibility, manualSorting (#522)", () => {
  const panelProps = {
    data: DATA,
    columns: COLS,
    getRowId: (r: Row) => r.id,
    persistKey: KEY,
    initialVisibility: { size: false },
    sorting: [] as SortingState,
    onSortingChange: () => {},
    manualSorting: true,
  };
  const first = render(<DataTable<Row> {...panelProps} />);
  const before = nameHeader().style.width;
  const resizer = within(nameHeader()).getByRole("separator");
  fireEvent.mouseDown(resizer, { clientX: 100 });
  fireEvent.mouseMove(document, { clientX: 180 });
  fireEvent.mouseUp(document);
  const widened = nameHeader().style.width;
  expect(widened).not.toBe(before);
  first.unmount();

  render(<DataTable<Row> {...panelProps} />);
  expect(nameHeader().style.width).toBe(widened);
  // initialVisibility still applies to a fresh store only: the saved envelope wins.
  expect(screen.queryByRole("columnheader", { name: /Size/ })).not.toBeInTheDocument();
});

test("column sizing survives a mount under React StrictMode (#522 root cause)", () => {
  // The app runs in StrictMode, which double-mounts every component and re-runs mount effects
  // with refs preserved: the reset effect's old boolean "skip first run" guard let the reset
  // fire on the second pass, wiping the just-restored layout. The value guard must not.
  localStorage.setItem(KEY, JSON.stringify({ columnSizing: { name: 230 } }));
  render(
    <StrictMode>
      <DataTable<Row> data={DATA} columns={COLS} getRowId={(r) => r.id} persistKey={KEY} />
    </StrictMode>,
  );
  expect(nameHeader().style.width).toBe("230px");
  const saved = JSON.parse(localStorage.getItem(KEY) ?? "{}");
  expect(saved.columnSizing?.name).toBe(230);
});


test("the horizontal scroll region has a caller-provided name and is keyboard focusable", () => {
  render(<DataTable<Row> data={DATA} columns={COLS} label="Inventory table" />);

  const region = screen.getByRole("region", { name: "Inventory table" });
  expect(region).toHaveClass("datatable-scroll");
  expect(region).toHaveAttribute("tabindex", "0");
  region.focus();
  expect(region).toHaveFocus();
});


test("controlled compact expansion keeps one row open with stable detail relationships", () => {
  function Controlled() {
    const [expanded, setExpanded] = useState<Record<string, boolean>>({});
    return (
      <DataTable<Row>
        data={DATA}
        columns={COLS}
        getRowId={(row) => row.id}
        density="compact"
        expanded={expanded}
        onExpandedChange={setExpanded}
        singleExpansion
        detailIdPrefix="inventory-detail"
        renderDetail={(row) => <p>Details for {row.name}</p>}
      />
    );
  }
  const { container } = render(<Controlled />);
  expect(container.querySelector(".datatable")).toHaveAttribute("data-density", "compact");
  const triggers = screen.getAllByRole("button", { name: "Expand details" });
  expect(triggers[0]).toHaveAttribute("aria-controls", "inventory-detail-r1");

  fireEvent.click(triggers[0]);
  expect(document.getElementById("inventory-detail-r1")).toHaveTextContent("Details for alpha");
  expect(screen.getAllByRole("button", { name: "Collapse details" })).toHaveLength(1);

  fireEvent.click(triggers[1]);
  expect(document.getElementById("inventory-detail-r2")).toHaveTextContent("Details for beta");
  expect(document.getElementById("inventory-detail-r1")).not.toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Collapse details" })).toHaveLength(1);
});

test("uncontrolled expansion still allows multiple open rows", () => {
  render(
    <DataTable<Row>
      data={DATA}
      columns={COLS}
      getRowId={(row) => row.id}
      renderDetail={(row) => <p>Details for {row.name}</p>}
    />,
  );
  const triggers = screen.getAllByRole("button", { name: "Expand details" });
  fireEvent.click(triggers[0]);
  fireEvent.click(triggers[1]);

  expect(screen.getByText("Details for alpha")).toBeInTheDocument();
  expect(screen.getByText("Details for beta")).toBeInTheDocument();
});


test("sort headers use buttons with active-only aria-sort and dedicated drag handles", () => {
  function Controlled() {
    const [sorting, setSorting] = useState<SortingState>([{ id: "size", desc: true }]);
    return (
      <DataTable<Row>
        data={DATA}
        columns={COLS}
        getRowId={(row) => row.id}
        sorting={sorting}
        onSortingChange={setSorting}
        manualSorting
      />
    );
  }
  render(<Controlled />);
  expect(nameHeader()).not.toHaveAttribute("aria-sort");
  expect(screen.getByRole("columnheader", { name: /Size/ })).toHaveAttribute("aria-sort", "descending");
  expect(within(nameHeader()).getByRole("button", { name: "Name" })).toHaveAttribute("aria-description", "Sortable");
  expect(within(screen.getByRole("columnheader", { name: /Size/ })).getByRole("button", { name: "Drag to reorder Size" })).toBeInTheDocument();

  fireEvent.click(within(nameHeader()).getByRole("button", { name: "Name" }));
  expect(nameHeader()).toHaveAttribute("aria-sort", "ascending");
  expect(screen.getByRole("columnheader", { name: /Size/ })).not.toHaveAttribute("aria-sort");
});

test("keyboard column movement reorders, announces, and preserves usable focus", () => {
  render(<DataTable<Row> data={DATA} columns={COLS} />);
  fireEvent.click(screen.getByRole("button", { name: "Columns" }));
  const moveLeft = screen.getByRole("button", { name: "Move Size left" });
  fireEvent.click(moveLeft);

  expect(screen.getAllByRole("columnheader").map((header) => header.textContent)[0]).toMatch(/Size/);
  expect(screen.getByRole("status")).toHaveTextContent("Size moved to position 1 of 2");
  expect(screen.getByRole("button", { name: "Move Size right" })).toHaveFocus();
  expect(screen.getByRole("button", { name: "Move Size left" })).toBeDisabled();
});

test("the v2 persistence key restores new choices without reading the old key", () => {
  localStorage.setItem("documents-table", JSON.stringify({ columnVisibility: { name: false } }));
  const first = render(<DataTable<Row> data={DATA} columns={COLS} persistKey="documents-table-v2" />);
  expect(nameHeader()).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Columns" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Size" }));
  first.unmount();

  render(<DataTable<Row> data={DATA} columns={COLS} persistKey="documents-table-v2" />);
  expect(nameHeader()).toBeInTheDocument();
  expect(screen.queryByRole("columnheader", { name: /Size/ })).not.toBeInTheDocument();
  expect(JSON.parse(localStorage.getItem("documents-table") ?? "{}")).toEqual({ columnVisibility: { name: false } });
});

type SelectRow = { id: string; name: string; size: number };
const SELECT_COLS: ColumnDef<SelectRow>[] = [
  { id: "select", header: () => <input type="checkbox" aria-label="Select all" readOnly /> },
  ...COLS.map((c) => ({ ...c, id: (c as { accessorKey: string }).accessorKey })),
];

const upgradeSelectLayout = (saved: { columnOrder?: string[] }) => ({
  columnVisibility: { select: true },
  columnOrder: ["select", ...(saved.columnOrder ?? ["name", "size"]).filter((id) => id !== "select")],
});

test("layoutVersion upgrades persisted layouts once without overriding later user choices (#891)", () => {
  localStorage.setItem(KEY, JSON.stringify({
    columnVisibility: { select: false },
    columnOrder: ["name", "size", "select"],
    columnSizing: { select: 40 },
  }));
  const props = {
    data: DATA as SelectRow[],
    columns: SELECT_COLS,
    persistKey: KEY,
    layoutVersion: 2,
    upgradeLayout: upgradeSelectLayout,
    columnLabels: { select: "Selection" },
  };
  const first = render(<DataTable<SelectRow> {...props} />);
  expect(screen.getByLabelText("Select all")).toBeInTheDocument();
  expect(document.querySelectorAll("thead th")[0]).toHaveTextContent("");

  fireEvent.click(screen.getByRole("button", { name: "Columns" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Selection" }));
  expect(screen.queryByLabelText("Select all")).not.toBeInTheDocument();
  first.unmount();

  render(<DataTable<SelectRow> {...props} />);
  expect(screen.queryByLabelText("Select all")).not.toBeInTheDocument();
});

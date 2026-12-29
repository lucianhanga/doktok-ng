import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import { PhoneExpandButton, RowHoverActions, TileHoverActions } from "./TileHoverActions";

test("TileHoverActions fires expand and open callbacks without bubbling to card", () => {
  const onExpand = vi.fn();
  const onOpen = vi.fn();
  const onCard = vi.fn();
  render(
    <div onClick={onCard}>
      <TileHoverActions title="Brief Keilmann" onExpand={onExpand} onOpen={onOpen} />
    </div>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Expand preview of Brief Keilmann" }));
  expect(onExpand).toHaveBeenCalledTimes(1);
  expect(onOpen).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Open document view for Brief Keilmann" }));
  expect(onOpen).toHaveBeenCalledTimes(1);
  expect(onCard).not.toHaveBeenCalled();
});

test("TileHoverActions exposes caption pills and accessible labels", () => {
  render(<TileHoverActions title="Doc A" onExpand={vi.fn()} onOpen={vi.fn()} />);
  expect(screen.getByText("Expand")).toBeInTheDocument();
  expect(screen.getByText("Open view")).toBeInTheDocument();
  expect(document.querySelector(".thumb-hover-layer")).not.toBeNull();
});

test("PhoneExpandButton fires only onExpand and never bubbles to tile", () => {
  const onExpand = vi.fn();
  const onCard = vi.fn();
  render(
    <div onClick={onCard}>
      <PhoneExpandButton title="Phone Doc" onExpand={onExpand} />
    </div>,
  );
  const btn = screen.getByRole("button", { name: "Expand preview of Phone Doc" });
  expect(btn.className).toBe("phone-mini-expand");
  fireEvent.click(btn);
  expect(onExpand).toHaveBeenCalledTimes(1);
  expect(onCard).not.toHaveBeenCalled();
});

test("RowHoverActions fires callbacks and never bubbles to row", () => {
  const onExpand = vi.fn();
  const onOpen = vi.fn();
  const onRow = vi.fn();
  render(
    <tr onClick={onRow}>
      <td>
        <RowHoverActions title="Row Doc" onExpand={onExpand} onOpen={onOpen} />
      </td>
    </tr>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Expand preview of Row Doc" }));
  fireEvent.click(screen.getByRole("button", { name: "Open document view for Row Doc" }));
  expect(onExpand).toHaveBeenCalledTimes(1);
  expect(onOpen).toHaveBeenCalledTimes(1);
  expect(onRow).not.toHaveBeenCalled();
});

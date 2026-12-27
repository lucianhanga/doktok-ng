import { cleanup, render, screen, waitFor, fireEvent } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, test } from "vitest";
import { useBackLayer, _resetBackLayersForTests } from "./backLayers";

function LayerBox({
  label,
  children,
}: {
  label: string;
  children?: (close: () => void) => React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const close = useBackLayer(open, () => setOpen(false), label);
  return (
    <div>
      <button type="button" onClick={() => setOpen(true)}>
        Open {label}
      </button>
      {open && (
        <div role="dialog" aria-label={label}>
          <span>{label} open</span>
          <button type="button" onClick={close}>
            Close {label}
          </button>
          {children?.(close)}
        </div>
      )}
    </div>
  );
}

beforeEach(() => {
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/documents");
});

afterEach(() => {
  cleanup();
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/documents");
});

test("hardware Back (popstate) closes only the topmost open layer, in LIFO order", async () => {
  render(
    <div>
      <LayerBox label="detail" />
      <LayerBox label="modal" />
    </div>,
  );
  const startLen = window.history.length;

  fireEvent.click(screen.getByRole("button", { name: "Open detail" }));
  fireEvent.click(screen.getByRole("button", { name: "Open modal" }));
  expect(screen.getByRole("dialog", { name: "detail" })).toBeInTheDocument();
  expect(screen.getByRole("dialog", { name: "modal" })).toBeInTheDocument();

  // Simulate browser Back: move history pointer back and dispatch popstate with new state.
  window.history.go(-1);
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "modal" })).toBeNull());
  expect(screen.getByRole("dialog", { name: "detail" })).toBeInTheDocument();
  expect(window.location.hash).toBe("#/documents");

  window.history.go(-1);
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "detail" })).toBeNull());
  expect(window.history.length).toBeGreaterThanOrEqual(startLen);
});

test("UI close button and hardware Back share one close path (onClose runs once)", async () => {
  let closeCount = 0;
  function Counter() {
    const [open, setOpen] = useState(false);
    const close = useBackLayer(open, () => {
      closeCount += 1;
      setOpen(false);
    }, "counter");
    return (
      <div>
        <button type="button" onClick={() => setOpen(true)}>open</button>
        {open && <button type="button" onClick={close}>ui-close</button>}
      </div>
    );
  }
  render(<Counter />);
  fireEvent.click(screen.getByRole("button", { name: "open" }));
  expect(screen.getByRole("button", { name: "ui-close" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "ui-close" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "ui-close" })).toBeNull());
  expect(closeCount).toBe(1);
});

test("closing a layer from parent state (without UI close) leaves no dead token on current entry", async () => {
  function ParentControlled({ open }: { open: boolean }) {
    useBackLayer(open, () => {}, "external");
    return <span>{open ? "open" : "closed"}</span>;
  }
  const { rerender } = render(<ParentControlled open={true} />);
  expect(window.history.state?.doktokLayer).toBeTruthy();

  rerender(<ParentControlled open={false} />);
  expect(window.history.state?.doktokLayer).toBeUndefined();

  // Back now should NOT land on a dead token
  window.history.go(-1);
  await waitFor(() => expect(screen.getByText("closed")).toBeInTheDocument());
});

test("hash navigation to another tab releases open layer without re-opening on popstate", async () => {
  render(<LayerBox label="chat-drawer" />);
  fireEvent.click(screen.getByRole("button", { name: "Open chat-drawer" }));
  expect(screen.getByRole("dialog", { name: "chat-drawer" })).toBeInTheDocument();

  window.location.hash = "#/chat";
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "chat-drawer" })).toBeNull());

  window.history.back();
  await waitFor(() => expect(window.location.hash).toBe("#/documents"));
  expect(screen.queryByRole("dialog", { name: "chat-drawer" })).toBeNull();
});

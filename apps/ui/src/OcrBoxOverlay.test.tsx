import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";

import { OcrBoxOverlay } from "./OcrBoxOverlay";

const pages = [
  {
    page_number: 1,
    width_px: 100,
    height_px: 200,
    dpi: 200,
    lines: [{ text: "Hello world", x0: 10, y0: 20, x1: 60, y1: 40 }],
  },
];

test("draws OCR boxes over the page image and toggles them", async () => {
  // The page image loads via AuthImg (authenticated fetch -> blob URL).
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(new Blob(["png"], { type: "image/png" }), { status: 200 })),
  );
  render(<OcrBoxOverlay docId="d1" pages={pages} />);

  expect(await screen.findByAltText("Page 1")).toBeInTheDocument();
  // Each line becomes a box positioned by proportion, with its text as the tooltip.
  const box = screen.getByTitle("Hello world");
  expect(box).toBeInTheDocument();
  expect(box.style.left).toBe("10%"); // x0/width_px
  expect(box.style.width).toBe("50%"); // (x1-x0)/width_px

  // "Show text regions" is on by default; unchecking hides the boxes.
  await userEvent.click(screen.getByRole("checkbox"));
  expect(screen.queryByTitle("Hello world")).not.toBeInTheDocument();
});

function stubPngFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(new Blob(["png"], { type: "image/png" }), { status: 200 })),
  );
}

test("embedded mode omits toolbar/pager and never aria-hides the boxes wrapper", async () => {
  stubPngFetch();
  const { container } = render(
    <OcrBoxOverlay docId="d1" pages={pages} embedded pageNumber={1} showBoxes index={0} />,
  );
  expect(await screen.findByAltText("Page 1")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.queryByText("Page 1 / 1")).not.toBeInTheDocument();
  const boxes = container.querySelector(".ocr-overlay-boxes");
  expect(boxes).not.toBeNull();
  expect(boxes).not.toHaveAttribute("aria-hidden");
  expect(container.querySelector(".ocr-overlay-embedded")).not.toBeNull();
});

test("embedded mode renders keyboard-skipping clickable buttons and reports selection", async () => {
  stubPngFetch();
  const onSelectLine = vi.fn();
  const { rerender } = render(
    <OcrBoxOverlay
      docId="d1"
      pages={pages}
      embedded
      pageNumber={1}
      showBoxes
      selectedLine={null}
      onSelectLine={onSelectLine}
    />,
  );
  const box = await screen.findByRole("button", { name: "Text region 1: Hello world" });
  expect(box.tabIndex).toBe(-1);
  expect(box).toHaveAttribute("aria-pressed", "false");
  await userEvent.click(box);
  expect(onSelectLine).toHaveBeenCalledWith(0);

  rerender(
    <OcrBoxOverlay
      docId="d1"
      pages={pages}
      embedded
      pageNumber={1}
      showBoxes
      selectedLine={0}
      onSelectLine={onSelectLine}
    />,
  );
  expect(screen.getByRole("button", { name: "Text region 1: Hello world" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("button", { name: "Text region 1: Hello world" })).toHaveClass("selected");
});

test("embedded mode renders page image even when layout lacks that page and hides boxes when showBoxes=false", async () => {
  stubPngFetch();
  const { rerender } = render(
    <OcrBoxOverlay docId="d1" pages={pages} embedded pageNumber={2} showBoxes />,
  );
  expect(await screen.findByAltText("Page 2")).toBeInTheDocument();
  expect(screen.queryByTitle("Hello world")).not.toBeInTheDocument();

  rerender(<OcrBoxOverlay docId="d1" pages={pages} embedded pageNumber={1} showBoxes={false} />);
  expect(await screen.findByAltText("Page 1")).toBeInTheDocument();
  expect(screen.queryByTitle("Hello world")).not.toBeInTheDocument();
});

test("embedded mode forwards page image fetch failures to onImageError", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("missing", { status: 404 })),
  );
  const onImageError = vi.fn();
  render(
    <OcrBoxOverlay docId="d1" pages={pages} embedded pageNumber={1} onImageError={onImageError} />,
  );
  await waitFor(() => expect(onImageError).toHaveBeenCalled());
});

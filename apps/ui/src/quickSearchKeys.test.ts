import { afterEach, expect, test } from "vitest";

import { isTypingTarget, shouldHandleSlash } from "./quickSearchKeys";

afterEach(() => {
  document.body.innerHTML = "";
});

test("isTypingTarget detects input, textarea, select and contentEditable", () => {
  const input = document.createElement("input");
  const textarea = document.createElement("textarea");
  const select = document.createElement("select");
  const editable = document.createElement("div");
  editable.contentEditable = "true";
  editable.setAttribute("contenteditable", "true");
  const child = document.createElement("span");
  editable.appendChild(child);
  document.body.append(input, textarea, select, editable);

  expect(isTypingTarget(input)).toBe(true);
  expect(isTypingTarget(textarea)).toBe(true);
  expect(isTypingTarget(select)).toBe(true);
  expect(isTypingTarget(editable)).toBe(true);
  expect(isTypingTarget(child)).toBe(true);
  expect(isTypingTarget(document.body)).toBe(false);
  expect(isTypingTarget(null)).toBe(false);
});

test("shouldHandleSlash only fires for plain / outside typing targets", () => {
  const input = document.createElement("input");
  document.body.append(input);
  const plain = new KeyboardEvent("keydown", { key: "/", bubbles: true });
  expect(shouldHandleSlash(plain)).toBe(true);
  expect(
    shouldHandleSlash(new KeyboardEvent("keydown", { key: "/", metaKey: true, bubbles: true })),
  ).toBe(false);
  expect(
    shouldHandleSlash(new KeyboardEvent("keydown", { key: "/", ctrlKey: true, bubbles: true })),
  ).toBe(false);
  expect(
    shouldHandleSlash(new KeyboardEvent("keydown", { key: "/", altKey: true, bubbles: true })),
  ).toBe(false);
  expect(
    shouldHandleSlash(new KeyboardEvent("keydown", { key: "k", bubbles: true })),
  ).toBe(false);

  Object.defineProperty(plain, "target", { value: input });
  expect(shouldHandleSlash(plain)).toBe(false);
});

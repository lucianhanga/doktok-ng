import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { PhoneConversationsFull } from "./PhoneConversationsFull";
import type { ChatThread } from "./api";

afterEach(cleanup);

function mk(id: string, title: string, preview: string, hoursAgo: number): ChatThread {
  const ts = new Date(Date.now() - hoursAgo * 3600e3).toISOString();
  return {
    id,
    title,
    preview,
    created_at: ts,
    updated_at: ts,
    message_count: 4,
  };
}

const THREADS: ChatThread[] = [
  mk("t1", "Citizenship", "When did Viviana become a German citizen?", 2),
  mk("t2", "Passports", "How many passports are registered?", 30),
  mk("t3", "Taxes", "Liste mir alle Steuerbescheide auf.", 24 * 20),
];

function renderList(overrides: Partial<Parameters<typeof PhoneConversationsFull>[0]> = {}) {
  const props = {
    threads: THREADS,
    activeId: "t1",
    streamingIds: new Set(["t2"]),
    unreadIds: new Set<string>(),
    onResume: vi.fn(),
    onDelete: vi.fn(),
    onRename: vi.fn(),
    onNew: vi.fn(),
    onClose: vi.fn(),
    ...overrides,
  };
  render(<PhoneConversationsFull {...props} />);
  return props;
}

test("L2 phone conversations render date groups, first-question preview and meta", () => {
  renderList();
  expect(screen.getByRole("dialog", { name: "Conversations full view" })).toBeInTheDocument();
  expect(screen.getByText("Today")).toBeInTheDocument();
  expect(screen.getByText("Yesterday")).toBeInTheDocument();
  expect(screen.getByText("Earlier")).toBeInTheDocument();
  expect(screen.getByText("When did Viviana become a German citizen?")).toBeInTheDocument();
  expect(screen.getByText("How many passports are registered?")).toBeInTheDocument();
  expect(screen.getByText("Running…")).toBeInTheDocument();
});

test("search matches title and question preview; row click resumes and closes", () => {
  const props = renderList();
  fireEvent.change(screen.getByRole("searchbox", { name: "Search conversations" }), {
    target: { value: "steuerbescheide" },
  });
  expect(screen.queryByText("Citizenship")).toBeNull();
  expect(screen.getByText("Taxes")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /^Taxes/ }));
  expect(props.onResume).toHaveBeenCalledWith("t3");
  expect(props.onClose).toHaveBeenCalled();
});

test("Rename inline form calls onRename; Delete calls onDelete; + New and Back close", () => {
  const props = renderList();
  fireEvent.click(screen.getByRole("button", { name: "Rename Passports" }));
  const input = screen.getByRole("textbox", { name: "Rename conversation" });
  fireEvent.change(input, { target: { value: "Passport count 2026" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(props.onRename).toHaveBeenCalledWith("t2", "Passport count 2026");

  fireEvent.click(screen.getByRole("button", { name: "Delete Taxes" }));
  expect(props.onDelete).toHaveBeenCalledWith("t3");

  fireEvent.click(screen.getByRole("button", { name: "+ New" }));
  expect(props.onNew).toHaveBeenCalled();
  expect(props.onClose).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole("button", { name: "Back to chat" }));
  expect(props.onClose).toHaveBeenCalledTimes(2);
  expect(within(screen.getByRole("dialog")).getAllByRole("listitem")).toHaveLength(3);
});

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";
import { speakAnswerAloud } from "./tts";
import type { SpeechResultEventLike, SpeechResultLike } from "./speechRecognition";

vi.mock("./tts", () => ({
  speakAnswerAloud: vi.fn(() => true),
  stopSpeaking: vi.fn(),
}));

const speakMock = vi.mocked(speakAnswerAloud);

class FakeChromeSpeech {
  static instances: FakeChromeSpeech[] = [];
  lang = "";
  continuous = false;
  interimResults = false;
  maxAlternatives = 1;
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onresult: ((e: SpeechResultEventLike) => void) | null = null;
  onerror: ((e: { error: string }) => void) | null = null;
  constructor() { FakeChromeSpeech.instances.push(this); }
  start() { this.onstart?.(); }
  stop() { this.onend?.(); }
  abort() { this.onend?.(); }
}

function sseResponse(frames: unknown[], crlf = false): Response {
  const enc = new TextEncoder();
  const sep = crlf ? "\r\n\r\n" : "\n\n";
  return new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        for (const f of frames) c.enqueue(enc.encode(`data: ${JSON.stringify(f)}${sep}`));
        c.close();
      },
    }),
    { status: 200 },
  );
}

function msg(id: string, role: "user" | "assistant", content: string) {
  return { id, role, content, created_at: "2026-06-14T00:00:00Z" };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  FakeChromeSpeech.instances = [];
  speakMock.mockClear();
});

afterEach(() => {
  vi.useRealTimers();
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

async function askText(text: string) {
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
}

describe("ChatPanel failed & incomplete stream handling (#1199)", () => {
  it("SSE error + done shows persistent role=alert banner on failed turn, no ungrounded warning or TTS, with retry reachable", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "t-err", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        return sseResponse([
          { type: "token", delta: "Partial broken tokens" },
          { type: "error", message: "Model backend crashed" },
          { type: "done", grounded: false },
        ], true); // also exercises CRLF end-to-end in ChatPanel
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }));

    const { container } = render(<ChatPanel />);
    await askText("What is the invoice total?");
    await screen.findByText("Model backend crashed");

    const alert = screen.getByText("Model backend crashed");
    expect(alert.getAttribute("role")).toBe("alert");
    expect(container.querySelector(".chat-b-turn--failed")).not.toBeNull();
    expect(screen.queryByText(/isn't grounded in your documents/i)).not.toBeInTheDocument();
    expect(speakMock).not.toHaveBeenCalled(); // failed turn must never be narrated

    // Retry right there via Deep dive on the failed turn is reachable.
    const dd = screen.getByRole("button", { name: "Deep dive" });
    expect(dd).toBeEnabled();
  });

  it("clean EOF before done shows incomplete failure banner and Deep dive retries successfully", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "t-eof", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        calls += 1;
        if (calls === 1) {
          // Clean close after tokens, without done (proxy timeout behavior).
          return sseResponse([{ type: "token", delta: "Truncated fragment" }]);
        }
        return sseResponse([
          { type: "token", delta: "Retried full answer" },
          { type: "done", grounded: true, agent_mode: "agentic" },
        ]);
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }));

    render(<ChatPanel />);
    await askText("Question with truncated stream");
    await screen.findByText(/Answer stream ended before completion\./);
    expect(screen.getByText(/Answer stream ended before completion\./).getAttribute("role")).toBe("alert");
    expect(speakMock).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Deep dive" }));
    await screen.findByText("Retried full answer");
    expect(calls).toBe(2);
  });

  it("failed local exchange does not phantom-duplicate after switching threads and back", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads/t1/messages")) {
        return new Response(JSON.stringify([msg("u0", "user", "earlier persisted"), msg("a0", "assistant", "earlier answer")]), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/threads/t2/messages")) {
        return new Response(JSON.stringify([msg("u2", "user", "other thread q"), msg("a2", "assistant", "other thread a")]), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        return sseResponse([
          { type: "token", delta: "broken partial" },
          { type: "error", message: "Stream blew up" },
          { type: "done", grounded: false },
        ]);
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([
          { id: "t1", title: "First thread", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 2 },
          { id: "t2", title: "Second thread", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 2 },
        ]), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }));

    render(<ChatPanel />);
    await screen.findByTitle("First thread");
    await userEvent.click(screen.getByTitle("First thread"));
    await screen.findByText("earlier answer");
    await askText("Question that will fail");
    await screen.findByText("Stream blew up");
    expect(screen.getByText("broken partial")).toBeInTheDocument();

    await userEvent.click(screen.getByTitle("Second thread"));
    await screen.findByText("other thread a");
    await userEvent.click(screen.getByTitle("First thread"));
    await screen.findByText("earlier answer");
    // Reloaded from persisted server messages: no local failed phantom turn remains.
    expect(screen.queryByText("Stream blew up")).not.toBeInTheDocument();
    expect(screen.queryByText("Question that will fail")).not.toBeInTheDocument();
    expect(screen.getAllByText("earlier persisted")).toHaveLength(1);
  });

  it("background stream failure shows failed indicator (no unread badge) and no onBackgroundDone or TTS", async () => {
    let streamCtrl!: ReadableStreamDefaultController<Uint8Array>;
    const enc = new TextEncoder();
    const onBackgroundDone = vi.fn();
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "thr-bg", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        const body = new ReadableStream<Uint8Array>({ start(c) { streamCtrl = c; } });
        return new Response(body, { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([
          { id: "thr-bg", title: "Background thread", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 0 },
        ]), { status: 200 });
      }
      if (url.includes("/messages")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }));

    const { rerender } = render(<ChatPanel active={true} onBackgroundDone={onBackgroundDone} />);
    await askText("Background question");
    await waitFor(() => expect(streamCtrl).toBeDefined());
    fireEvent.click(screen.getByRole("button", { name: "+ New conversation" }));

    // Switch off tab so a success would have fired onBackgroundDone.
    rerender(<ChatPanel active={false} onBackgroundDone={onBackgroundDone} />);
    await act(async () => {
      streamCtrl.enqueue(enc.encode(`data: ${JSON.stringify({ type: "token", delta: "partial bg" })}\n\n`));
      streamCtrl.enqueue(enc.encode(`data: ${JSON.stringify({ type: "error", message: "bg failed" })}\n\n`));
      streamCtrl.enqueue(enc.encode(`data: ${JSON.stringify({ type: "done", grounded: false })}\n\n`));
      streamCtrl.close();
      await Promise.resolve();
    });
    rerender(<ChatPanel active={true} onBackgroundDone={onBackgroundDone} />);

    expect(await screen.findByLabelText("Answer failed")).toBeInTheDocument();
    expect(screen.queryByLabelText("Unread reply")).not.toBeInTheDocument();
    expect(onBackgroundDone).not.toHaveBeenCalled();
    expect(speakMock).not.toHaveBeenCalled();
  });

  it("background HTTP 429 failure retains visible failed indicator on that thread", async () => {
    let respondHttp!: (r: Response) => void;
    let streamRequested = false;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "thr-http", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        streamRequested = true;
        return new Promise<Response>((res) => { respondHttp = res; });
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([
          { id: "thr-http", title: "HTTP fail thread", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 0 },
        ]), { status: 200 });
      }
      if (url.includes("/messages")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }));

    render(<ChatPanel />);
    await askText("Background http failure");
    await waitFor(() => expect(streamRequested).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "+ New conversation" }));

    await act(async () => {
      respondHttp(new Response(JSON.stringify({ detail: "Too many concurrent requests" }), { status: 429 }));
      await Promise.resolve();
    });
    expect(await screen.findByLabelText("Answer failed")).toBeInTheDocument();
    expect(screen.queryByLabelText("Unread reply")).not.toBeInTheDocument();
    // Opening the failed background thread clears the indicator.
    await userEvent.click(screen.getByTitle("HTTP fail thread"));
    await waitFor(() => expect(screen.queryByLabelText("Answer failed")).not.toBeInTheDocument());
  });

  it("hands-free with ttsEnabled=false never restarts mic after failed voice turn", async () => {
    (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "t-vfail", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        return sseResponse([
          { type: "error", message: "Voice answer failed" },
          { type: "done", grounded: false },
        ]);
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }));

    render(<ChatPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("Hands-free continue listening"));
    await userEvent.click(screen.getByLabelText("Read answers aloud"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    const results = [{ isFinal: true, length: 1, 0: { transcript: "Sprachfrage" } }] as unknown as SpeechResultLike[];
    act(() => FakeChromeSpeech.instances[0].onresult?.({ resultIndex: 0, results: results as ArrayLike<SpeechResultLike> }));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await screen.findByText("Voice answer failed");
    await new Promise((r) => setTimeout(r, 1000));
    expect(FakeChromeSpeech.instances).toHaveLength(1);
    expect(speakMock).not.toHaveBeenCalled();
  }, 10000);
});

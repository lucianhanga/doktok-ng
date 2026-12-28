import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";
import type { SpeechResultEventLike, SpeechResultLike } from "./speechRecognition";

class FakeChromeSpeech {
  static instances: FakeChromeSpeech[] = [];
  lang = "";
  continuous = false;
  interimResults = false;
  maxAlternatives = 1;
  processLocally?: boolean;
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onresult: ((e: SpeechResultEventLike) => void) | null = null;
  onerror: ((e: { error: string }) => void) | null = null;
  started = 0;
  stopped = 0;
  aborted = 0;

  constructor() {
    FakeChromeSpeech.instances.push(this);
  }
  start() { this.started++; this.onstart?.(); }
  stop() { this.stopped++; }
  abort() { this.aborted++; }

  emitFinal(text: string) {
    const results = [{ isFinal: true, length: 1, 0: { transcript: text } }] as unknown as SpeechResultLike[];
    this.onresult?.({ resultIndex: 0, results: results as ArrayLike<SpeechResultLike> });
  }
}

let streamBodies: string[];

function installFetch() {
  streamBodies = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/stream")) {
        streamBodies.push(String(init?.body ?? ""));
        const enc = new TextEncoder();
        return new Response(
          new ReadableStream<Uint8Array>({
            start(c) {
              c.enqueue(enc.encode(`data: ${JSON.stringify({ type: "done", grounded: true })}\n\n`));
              c.close();
            },
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "new-thread", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads") && !url.includes("/messages")) {
        return new Response(
          JSON.stringify([
            { id: "tA", title: "Thread A", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", message_count: 2 },
            { id: "tB", title: "Thread B", created_at: "2026-01-02T00:00:00Z", updated_at: "2026-01-02T00:00:00Z", message_count: 2 },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("/messages")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }),
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  FakeChromeSpeech.instances = [];
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
  installFetch();
});

afterEach(() => {
  vi.useRealTimers();
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

function startSpeaking() {
  fireEvent.click(screen.getByRole("button", { name: "Speak" }));
  fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
}

describe("ChatPanel voice cancel/abort never auto-sends (#1196)", () => {
  it("switching to Write mid-dictation cancels recognition without auto-sending partial speech", async () => {
    vi.useFakeTimers();
    render(<ChatPanel />);
    startSpeaking();
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emitFinal("Half a sentence about"));
    fireEvent.click(screen.getByRole("button", { name: "Write" }));
    expect(rec.aborted).toBeGreaterThanOrEqual(1);
    act(() => {
      rec.onend?.();
      vi.runAllTimers();
    });
    expect(streamBodies).toHaveLength(0);
    expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("");
  });

  it("New Chat mid-dictation cancels recognition without auto-sending", async () => {
    vi.useFakeTimers();
    render(<ChatPanel />);
    startSpeaking();
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emitFinal("Dictated for old chat"));
    fireEvent.click(screen.getByRole("button", { name: "+ New conversation" }));
    act(() => {
      rec.onend?.();
      vi.runAllTimers();
    });
    expect(streamBodies).toHaveLength(0);
  });

  it("switching threads via resume mid-dictation cancels mic and never posts into new thread", async () => {
    render(<ChatPanel />);
    await screen.findByTitle("Thread B");
    startSpeaking();
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emitFinal("Speech meant for thread A"));
    await waitFor(() => expect(screen.getByText("Speech meant for thread A")).toBeInTheDocument());

    fireEvent.click(screen.getByTitle("Thread B"));
    expect(rec.aborted).toBeGreaterThanOrEqual(1);
    act(() => {
      rec.onend?.();
    });
    await new Promise((r) => setTimeout(r, 30));
    expect(streamBodies).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Stop voice dictation" })).not.toBeInTheDocument();
  });

  it("switching Chat tab inactive (active=false) cancels dictation without auto-send", async () => {
    vi.useFakeTimers();
    const { rerender } = render(<ChatPanel active={true} />);
    startSpeaking();
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emitFinal("Off tab speech"));
    rerender(<ChatPanel active={false} />);
    expect(rec.aborted).toBeGreaterThanOrEqual(1);
    act(() => {
      rec.onend?.();
      vi.runAllTimers();
    });
    expect(streamBodies).toHaveLength(0);
  });

  it("unmount right after manual Stop clears pending auto-send timer so ask never fires", () => {
    vi.useFakeTimers();
    const { unmount } = render(<ChatPanel />);
    startSpeaking();
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emitFinal("Do not send after unmount"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    unmount();
    act(() => vi.runAllTimers());
    expect(streamBodies).toHaveLength(0);
  });

  it("unmount while listening disposes session and never sends even if onEnd fires late", () => {
    vi.useFakeTimers();
    const { unmount } = render(<ChatPanel />);
    startSpeaking();
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emitFinal("Unmounted dictation"));
    unmount();
    act(() => {
      rec.onend?.();
      vi.runAllTimers();
    });
    expect(streamBodies).toHaveLength(0);
  });
});

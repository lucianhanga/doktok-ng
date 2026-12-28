import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";
import { speakAnswerAloud, stopSpeaking } from "./tts";
import type { SpeechResultEventLike, SpeechResultLike } from "./speechRecognition";

vi.mock("./tts", () => ({
  speakAnswerAloud: vi.fn(() => true),
  stopSpeaking: vi.fn(),
}));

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
  stopped = 0;
  aborted = 0;

  constructor() {
    FakeChromeSpeech.instances.push(this);
  }
  start() { this.onstart?.(); }
  stop() { this.stopped++; this.onend?.(); }
  abort() { this.aborted++; }

  emitFinal(t: string) {
    const results = [{ isFinal: true, length: 1, 0: { transcript: t } }] as unknown as SpeechResultLike[];
    this.onresult?.({ resultIndex: 0, results: results as ArrayLike<SpeechResultLike> });
  }
}

const speakMock = vi.mocked(speakAnswerAloud);
const stopMock = vi.mocked(stopSpeaking);

function sseResponse(frames: unknown[]): Response {
  const enc = new TextEncoder();
  return new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        for (const f of frames) c.enqueue(enc.encode(`data: ${JSON.stringify(f)}\n\n`));
        c.close();
      },
    }),
    { status: 200 },
  );
}

let openStreams: Array<{ ctrl: ReadableStreamDefaultController<Uint8Array>; signal?: AbortSignal }>;
let deferStreams: boolean;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  FakeChromeSpeech.instances = [];
  openStreams = [];
  deferStreams = false;
  speakMock.mockReset();
  speakMock.mockReturnValue(true);
  stopMock.mockReset();
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/stream")) {
        const enc = new TextEncoder();
        if (deferStreams) {
          let ctrl!: ReadableStreamDefaultController<Uint8Array>;
          const body = new ReadableStream<Uint8Array>({ start(c) { ctrl = c; } });
          const signal = init?.signal ?? undefined;
          signal?.addEventListener("abort", () => {
            try { ctrl.error(new DOMException("aborted", "AbortError")); } catch { /* closed */ }
          });
          openStreams.push({ ctrl, signal });
          return new Response(body, { status: 200 });
        }
        void enc;
        return sseResponse([
          { type: "token", delta: "Ihre Antwort auf Deutsch." },
          { type: "sources", citations: [] },
          { type: "done", grounded: true },
        ]);
      }
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "thr-hf", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads") && !url.includes("/messages")) {
        return new Response(
          JSON.stringify([
            { id: "t1", title: "Thread One", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", message_count: 0 },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.useRealTimers();
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

async function enableHandsFree(disableTts = false) {
  fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
  await userEvent.click(screen.getByLabelText("Hands-free continue listening"));
  if (disableTts) await userEvent.click(screen.getByLabelText("Read answers aloud"));
  fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
}

function finishOpenStream(index: number, text = "Fertige Antwort") {
  const enc = new TextEncoder();
  const s = openStreams[index];
  s.ctrl.enqueue(enc.encode(`data: ${JSON.stringify({ type: "token", delta: text })}\n\n`));
  s.ctrl.enqueue(enc.encode(`data: ${JSON.stringify({ type: "done", grounded: true })}\n\n`));
  s.ctrl.close();
}

describe("ChatPanel hands-free & TTS off-tab / unmount safety (#1197)", () => {
  it("does not auto-narrate or restart mic when a voice stream finishes off-tab", async () => {
    deferStreams = true;
    const view = render(<ChatPanel active={true} />);
    await enableHandsFree();
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Frage mit Hands-free"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(openStreams).toHaveLength(1));

    view.rerender(<ChatPanel active={false} />);
    act(() => finishOpenStream(0));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 900));
    });
    expect(speakMock).not.toHaveBeenCalled();
    expect(FakeChromeSpeech.instances).toHaveLength(1);
  });

  it("hands-free loop still runs on active tab after TTS finishes when no stream is active", async () => {
    render(<ChatPanel active={true} />);
    await enableHandsFree();
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Aktive Hands-free Frage"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    expect(FakeChromeSpeech.instances).toHaveLength(1);

    act(() => speakMock.mock.calls[0][2]?.());
    await waitFor(() => expect(FakeChromeSpeech.instances.length).toBe(2), { timeout: 2000 });
  });

  it("does not start mic from ttsEnabled=false loop timer after switching off tab", async () => {
    deferStreams = true;
    const view = render(<ChatPanel active={true} />);
    await enableHandsFree(true);
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Frage ohne TTS"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(openStreams).toHaveLength(1));

    act(() => finishOpenStream(0));
    await screen.findByText("Fertige Antwort");
    // Timer (500ms -> 350ms) is pending; switching off tab must cancel it and block restarts.
    view.rerender(<ChatPanel active={false} />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 1100));
    });
    expect(speakMock).not.toHaveBeenCalled();
    expect(FakeChromeSpeech.instances).toHaveLength(1);
  });

  it("does not start mic after unmount when loop timers were pending", async () => {
    deferStreams = true;
    const view = render(<ChatPanel active={true} />);
    await enableHandsFree(true);
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Frage vor Unmount"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(openStreams).toHaveLength(1));

    act(() => finishOpenStream(0));
    await screen.findByText("Fertige Antwort");
    view.unmount();
    await new Promise((r) => setTimeout(r, 1000));
    expect(FakeChromeSpeech.instances).toHaveLength(1);
    expect(speakMock).not.toHaveBeenCalled();
  });

  it("switching off tab stops narration and stops live dictation without auto-send", async () => {
    const view = render(<ChatPanel active={true} />);
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Erste Frage"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("button", { name: "Stop narration" })).toBeInTheDocument();

    // Start dictation again manually, then go off tab.
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    expect(FakeChromeSpeech.instances.length).toBe(2);
    stopMock.mockClear();
    view.rerender(<ChatPanel active={false} />);
    expect(stopMock).toHaveBeenCalled();
    expect(FakeChromeSpeech.instances[1].aborted).toBeGreaterThanOrEqual(1);

    // Returning to tab shows narration was stopped (not left claiming "Stop narration").
    view.rerender(<ChatPanel active={true} />);
    expect(screen.queryByRole("button", { name: "Stop narration" })).not.toBeInTheDocument();
    expect(FakeChromeSpeech.instances).toHaveLength(2); // no auto mic restart
  });

  it("hands-free loop ignores another thread's background stream when current thread is idle", async () => {
    render(<ChatPanel active={true} />);
    await enableHandsFree();
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Erste Sprachfrage"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));

    // Start an open background stream on another thread.
    deferStreams = true;
    await screen.findByTitle("Thread One");
    fireEvent.click(screen.getByTitle("Thread One"));
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Andere Frage" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(openStreams).toHaveLength(1));

    // New Chat: current view is idle (no stream), background stream on thr-hf still open.
    fireEvent.click(screen.getByRole("button", { name: "+ New conversation" }));
    act(() => speakMock.mock.calls[0][2]?.());
    await waitFor(() => expect(FakeChromeSpeech.instances.length).toBe(2), { timeout: 2000 });
  });

  it("does not auto-restart mic off-tab even if TTS onEnd fires after going off tab", async () => {
    deferStreams = true;
    const view = render(<ChatPanel active={true} />);
    await enableHandsFree();
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Noch eine Frage"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(openStreams).toHaveLength(1));

    // Stream finishes while off tab -> auto TTS should not even start.
    view.rerender(<ChatPanel active={false} />);
    act(() => finishOpenStream(0));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 900));
    });
    expect(speakMock).not.toHaveBeenCalled();
    expect(FakeChromeSpeech.instances).toHaveLength(1);
  });
});

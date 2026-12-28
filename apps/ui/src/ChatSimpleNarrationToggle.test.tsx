import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

  constructor() {
    FakeChromeSpeech.instances.push(this);
  }
  start() { this.onstart?.(); }
  stop() { this.onend?.(); }
  abort() { this.onend?.(); }

  emitFinal(transcript: string) {
    const results = [{ isFinal: true, length: 1, 0: { transcript } }] as unknown as SpeechResultLike[];
    this.onresult?.({ resultIndex: 0, results: results as ArrayLike<SpeechResultLike> });
  }
}

function sseResponse(frames: unknown[]): Response {
  const enc = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of frames) controller.enqueue(enc.encode(`data: ${JSON.stringify(f)}\n\n`));
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

const speakMock = vi.mocked(speakAnswerAloud);
const stopMock = vi.mocked(stopSpeaking);

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  FakeChromeSpeech.instances = [];
  speakMock.mockReset();
  speakMock.mockReturnValue(true);
  stopMock.mockReset();
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "th-simple-narr", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/chat/stream")) {
        return sseResponse([
          { type: "token", delta: "Ihre Antwort auf Deutsch." },
          { type: "sources", citations: [] },
          { type: "done", grounded: true },
        ]);
      }
      return new Response("[]", { status: 200 });
    }),
  );
});

afterEach(() => {
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  vi.unstubAllGlobals();
});

describe("ChatPanel Simple mode narration toggle", () => {
  it("renders in Simple mode and toggles Stop -> Narrate again -> Stop on voice answers", async () => {
    render(<ChatPanel mode="simple" />);

    fireEvent.click(screen.getByRole("button", { name: "Speak question (choose language)" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Speak in Deutsch" }));
    expect(FakeChromeSpeech.instances.length).toBeGreaterThan(0);
    act(() => FakeChromeSpeech.instances[0].emitFinal("Wo ist der Führerschein von Daniel?"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    expect(speakMock.mock.calls[0][1]).toBe("de");

    const stopBtn = await screen.findByRole("button", { name: "Stop narration" });
    expect(stopBtn.textContent).toContain("Stop");
    expect(screen.queryByRole("button", { name: "Narrate again" })).not.toBeInTheDocument();

    fireEvent.click(stopBtn);
    expect(stopMock).toHaveBeenCalled();
    const againBtn = await screen.findByRole("button", { name: "Narrate again" });
    expect(againBtn.textContent).toContain("Narrate again");

    fireEvent.click(againBtn);
    expect(speakMock).toHaveBeenCalledTimes(2);
    expect(speakMock.mock.calls[1][1]).toBe("de");
    expect(await screen.findByRole("button", { name: "Stop narration" })).toBeInTheDocument();

    act(() => speakMock.mock.calls[1][2]?.());
    expect(await screen.findByRole("button", { name: "Narrate again" })).toBeInTheDocument();
  });

  it("shows Narrate again in Simple mode for a completed answer when speech is not playing", async () => {
    speakMock.mockReturnValue(false);
    render(<ChatPanel mode="simple" />);
    const input = screen.getByLabelText("Question");
    fireEvent.change(input, { target: { value: "Deutscher Führerschein Daniel" } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });

    const againBtn = await screen.findByRole("button", { name: "Narrate again" });
    fireEvent.click(againBtn);
    await waitFor(() => expect(speakMock).toHaveBeenCalled());
    expect(speakMock.mock.lastCall?.[0]).toContain("Ihre Antwort auf Deutsch.");
  });
});

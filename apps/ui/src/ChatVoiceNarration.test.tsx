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
        return new Response(JSON.stringify({ id: "th-narr", title: "", message_count: 0 }), { status: 200 });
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

async function dictateAndFinish(question: string) {
  fireEvent.click(screen.getByRole("button", { name: "Speak" }));
  fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
  act(() => FakeChromeSpeech.instances[0].emitFinal(question));
  fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
  await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
}

describe("ChatPanel narration toggle (#1184)", () => {
  it("auto TTS sets narrating (Stop), speech onEnd flips back to Narrate again, and click narrates again", async () => {
    render(<ChatPanel mode="advanced" />);
    await dictateAndFinish("Wann wurde Viviana eingebürgert?");

    expect(speakMock.mock.calls[0][1]).toBe("de");
    const stopBtn = await screen.findByRole("button", { name: "Stop narration" });
    expect(stopBtn.textContent).toContain("Stop");
    expect(screen.queryByRole("button", { name: "Narrate again" })).not.toBeInTheDocument();

    act(() => speakMock.mock.calls[0][2]?.());
    const againBtn = await screen.findByRole("button", { name: "Narrate again" });
    expect(againBtn.textContent).toContain("Narrate again");

    fireEvent.click(againBtn);
    expect(speakMock).toHaveBeenCalledTimes(2);
    expect(speakMock.mock.calls[1][0]).toContain("Ihre Antwort auf Deutsch.");
    expect(speakMock.mock.calls[1][1]).toBe("de");
    expect(await screen.findByRole("button", { name: "Stop narration" })).toBeInTheDocument();
  });

  it("manual Stop calls stopSpeaking, flips back to Narrate again and does not auto-restart hands-free", async () => {
    render(<ChatPanel mode="advanced" />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("Hands-free continue listening"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    await dictateAndFinish("Hallo DokTok");
    expect(await screen.findByRole("button", { name: "Stop narration" })).toBeInTheDocument();
    const instancesBeforeStop = FakeChromeSpeech.instances.length;

    fireEvent.click(screen.getByRole("button", { name: "Stop narration" }));
    expect(stopMock).toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: "Narrate again" })).toBeInTheDocument();

    // Even if a stale onEnd arrived afterwards, manual stop must not schedule hands-free listening.
    await new Promise((r) => setTimeout(r, 600));
    expect(FakeChromeSpeech.instances).toHaveLength(instancesBeforeStop);
    expect(screen.getByRole("button", { name: "Start voice dictation" })).toBeInTheDocument();
  });

  it("keeps Narrate again when speakAnswerAloud returns false and clears narration on barge-in and TTS toggle", async () => {
    speakMock.mockReturnValueOnce(true);
    render(<ChatPanel mode="advanced" />);
    await dictateAndFinish("Frage eins");

    speakMock.mockReturnValueOnce(false);
    fireEvent.click(screen.getByRole("button", { name: "Stop narration" }));
    fireEvent.click(await screen.findByRole("button", { name: "Narrate again" }));
    expect(await screen.findByRole("button", { name: "Narrate again" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Narrate again" }));
    expect(await screen.findByRole("button", { name: "Stop narration" })).toBeInTheDocument();

    // Barge-in: starting dictation stops narration state and speech.
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    expect(stopMock).toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: "Stop voice dictation" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop narration" })).not.toBeInTheDocument();
  });

  it("offering toggle for completed non-voice answers in Speak mode after onEnd", async () => {
    render(<ChatPanel mode="advanced" />);
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Getippte Frage" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));

    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    act(() => speakMock.mock.calls[0][2]?.());
    expect(await screen.findByRole("button", { name: "Narrate again" })).toBeInTheDocument();
  });
});

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";
import { speakAnswerAloud } from "./tts";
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
let answerText = "Ihre Antwort auf Deutsch.";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  answerText = "Ihre Antwort auf Deutsch.";
  FakeChromeSpeech.instances = [];
  speakMock.mockClear();
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "th-tts", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/chat/stream")) {
        return sseResponse([
          { type: "token", delta: answerText },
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

async function dictateQuestion(question: string) {
  fireEvent.click(screen.getByRole("button", { name: "Speak" }));
  fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
  act(() => FakeChromeSpeech.instances[0].emitFinal(question));
  fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
}

describe("ChatPanel TTS voice language and fallback notice (#1179)", () => {
  it("passes dictated German language to speakAnswerAloud, shows unavailable notice and replays", async () => {
    render(<ChatPanel mode="advanced" />);
    await dictateQuestion("Wann wurde Viviana eingebürgert?");

    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    const firstArgs = speakMock.mock.calls[0];
    expect(firstArgs[0]).toContain("Ihre Antwort auf Deutsch.");
    expect(firstArgs[1]).toBe("de");

    expect(await screen.findByRole("button", { name: "Stop narration" })).toBeInTheDocument();
    act(() => firstArgs[2]?.());
    const replayBtn = await screen.findByRole("button", { name: "Narrate again" });
    expect(replayBtn).toBeInTheDocument();

    act(() => firstArgs[4]?.onUnavailable?.("Ihre Antwort auf Deutsch."));
    expect(
      screen.getByText("Keine deutsche Stimme auf diesem Gerät verfügbar — Antwort wird nur als Text angezeigt."),
    ).toBeInTheDocument();

    fireEvent.click(replayBtn);
    expect(speakMock).toHaveBeenCalledTimes(2);
    expect(speakMock.mock.calls[1][0]).toContain("Ihre Antwort auf Deutsch.");
    expect(speakMock.mock.calls[1][1]).toBe("de");
  });

  it("uses Romanian TTS language and Romanian notice for a Romanian voice turn", async () => {
    answerText = "Răspunsul este 14 iunie.";
    render(<ChatPanel mode="advanced" />);
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    fireEvent.click(screen.getByRole("button", { name: "Voice language Română" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emitFinal("Când a devenit cetățean?"));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    expect(speakMock.mock.calls[0][1]).toBe("ro");

    act(() => speakMock.mock.calls[0][4]?.onUnavailable?.("Răspunsul este 14 iunie."));
    expect(screen.getByText(/Nicio voce română disponibilă/)).toBeInTheDocument();
  });

  it("falls back to selected mic voiceLang when draftVoiceLang is null and shows English notice", async () => {
    answerText = "The answer is 42.";
    render(<ChatPanel mode="advanced" />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    fireEvent.change(screen.getByLabelText("Voice recognition language"), { target: { value: "en" } });
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "What is the answer?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));

    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1));
    expect(speakMock.mock.calls[0][1]).toBe("en");
    act(() => speakMock.mock.calls[0][4]?.onUnavailable?.("The answer is 42."));
    expect(
      screen.getByText("No English voice available on this device — showing text only."),
    ).toBeInTheDocument();
  });
});

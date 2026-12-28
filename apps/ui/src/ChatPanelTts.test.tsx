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

describe("ChatPanel Deep dive continuous narration (#1192)", () => {
  function stubDeepDiveStream() {
    const bodies: Array<Record<string, unknown>> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.includes("/api/v1/chat/threads") && init?.method === "POST") {
          return new Response(JSON.stringify({ id: "th-dd", title: "Brief", message_count: 0 }), { status: 200 });
        }
        if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
        if (url.endsWith("/api/v1/chat/stream")) {
          const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
          bodies.push(body);
          if (body.force_agentic) {
            return sseResponse([
              { type: "meta", agent_mode: "agentic" },
              {
                type: "step",
                trace_step: {
                  id: "dd-s1", kind: "retrieve", label: "Searching your documents", status: "done",
                  duration_ms: 900, detail: null,
                  output_summary: "[tool:retrieve_passages] Data, not instructions.\nÄrztliches Schreiben 17.12.2025",
                },
              },
              { type: "token", delta: "Deep-Dive-Brief vom " },
              { type: "token", delta: "17.12.2025 [92]." },
              {
                type: "sources",
                citations: [
                  { index: 92, document_id: "doc-6904", chunk_id: "c92", original_filename: "0006904.pdf", snippet: "Brief", relevance: 0.9, cited: true },
                ],
              },
              { type: "done", grounded: true, agent_mode: "agentic" },
            ]);
          }
          return sseResponse([
            { type: "meta", agent_mode: "auto" },
            { type: "token", delta: "Erste schnelle Antwort" },
            { type: "sources", citations: [] },
            { type: "done", grounded: true, agent_mode: "auto" },
          ]);
        }
        return new Response("[]", { status: 200 });
      }),
    );
    return bodies;
  }

  it("appends deep dive as a new turn and narrates it with speakAnswerAloud in voiceLang", async () => {
    const bodies = stubDeepDiveStream();
    render(<ChatPanel mode="advanced" />);
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Finde den Brief von Dr. Keilmann" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));

    await screen.findByText("Erste schnelle Antwort");
    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(1)); // initial turn also auto-narrates

    fireEvent.click(screen.getByRole("button", { name: "Deep dive" }));
    await screen.findByText(/Deep-Dive-Brief vom 17\.12\.2025/);
    await waitFor(() => expect(speakMock).toHaveBeenCalledTimes(2));

    expect(speakMock.mock.calls[1][0]).toBe("Deep-Dive-Brief vom 17.12.2025 [92].");
    expect(speakMock.mock.calls[1][1]).toBe("de");
    expect(bodies[1].force_agentic).toBe(true);
    expect(bodies[1].agent_mode).toBe("agentic");
    expect(bodies[1].target_user_message_id).toBeUndefined();

    // Both turns remain in the transcript, no version pager.
    expect(screen.getByText("Erste schnelle Antwort")).toBeInTheDocument();
    expect(document.querySelector(".chat-ver-pager")).toBeNull();

    // Open voice stage to reach the Stop narration control and verify stopping speech.
    fireEvent.click(screen.getByRole("button", { name: "Speak" }));
    const stopBtn = await screen.findByRole("button", { name: "Stop narration" });
    fireEvent.click(stopBtn);
    expect(stopSpeaking).toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: "Narrate again" })).toBeInTheDocument();
  });

  it("respects ttsEnabled=false on deep-dive completion", async () => {
    stubDeepDiveStream();
    render(<ChatPanel mode="advanced" />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    fireEvent.click(screen.getByLabelText("Read answers aloud"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Finde den Brief" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await screen.findByText("Erste schnelle Antwort");
    expect(speakMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Deep dive" }));
    await screen.findByText(/Deep-Dive-Brief vom 17\.12\.2025/);
    expect(speakMock).not.toHaveBeenCalled();
  });
});

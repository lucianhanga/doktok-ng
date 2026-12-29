import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

  constructor() {
    FakeChromeSpeech.instances.push(this);
  }
  start() { this.started++; this.onstart?.(); }
  stop() { this.stopped++; this.onend?.(); }
  abort() { this.stopped++; }

  emit(items: Array<{ t: string; final: boolean }>) {
    const results = items.map((x) => ({ isFinal: x.final, length: 1, 0: { transcript: x.t } })) as unknown as SpeechResultLike[];
    this.onresult?.({ resultIndex: 0, results: results as ArrayLike<SpeechResultLike> });
  }
}

interface FakeUtterance {
  text: string;
  lang: string;
  onend: (() => void) | null;
  onerror: (() => void) | null;
}

let spokenUtterances: FakeUtterance[] = [];
let synthCancelCount = 0;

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

let streamBodies: string[];
let answerText = "Ihre Antwort auf Deutsch.";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  streamBodies = [];
  spokenUtterances = [];
  synthCancelCount = 0;
  answerText = "Ihre Antwort auf Deutsch.";
  FakeChromeSpeech.instances = [];
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
  vi.stubGlobal("SpeechSynthesisUtterance", class {
    text: string;
    lang = "";
    rate = 1;
    voice: unknown = null;
    onend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(t: string) {
      this.text = t;
      spokenUtterances.push(this as unknown as FakeUtterance);
    }
  });
  Object.defineProperty(window, "speechSynthesis", {
    configurable: true,
    value: {
      speak: () => {},
      cancel: () => { synthCancelCount++; },
      getVoices: () => [
        { lang: "de-DE", name: "Anna DE", localService: true } as SpeechSynthesisVoice,
        { lang: "en-US", name: "Samantha EN", localService: true } as SpeechSynthesisVoice,
        { lang: "ro-RO", name: "Ioana RO", localService: true } as SpeechSynthesisVoice,
      ],
    },
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "th-v1", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response("[]", { status: 200 });
      }
      if (url.includes("/api/v1/chat/stream")) {
        streamBodies.push(String(init?.body ?? ""));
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
  vi.useRealTimers();
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
  vi.unstubAllGlobals();
  localStorage.clear();
});

function enterSpeak() {
  const btn = screen.getByRole("button", { name: "Speak" });
  if (btn.getAttribute("aria-pressed") !== "true") fireEvent.click(btn);
}

describe("ChatPanel Write/Speak composer (Epic #848 Variant 1)", () => {
  it("defaults to Write (languages hidden) and reveals Speak language pills and voice defaults on Speak", async () => {
    render(<ChatPanel />);
    expect(screen.getByRole("button", { name: "Write" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "Voice language Deutsch" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Voice mode" })).not.toBeInTheDocument();

    enterSpeak();
    const stage = screen.getByRole("region", { name: "Voice mode" });
    expect(stage).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Speak" })).toHaveAttribute("aria-pressed", "true");
    // Languages appear only in Speak; Auto-send / TTS toggles stay out of the bar (in + menu).
    expect(screen.getByRole("button", { name: "Voice language Deutsch" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/Ready — click orb to speak in Deutsch/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Read answers aloud")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Auto-send after dictation")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    expect(screen.getByLabelText("Auto-send after dictation")).toBeChecked();
    expect(screen.getByLabelText("Read answers aloud")).toBeChecked();
    expect(screen.getByLabelText("Hands-free continue listening")).not.toBeChecked();
  });

  it("dictates in German into the Speak bar, auto-sends on stop and speaks the answer in de-DE", async () => {
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    const rec = FakeChromeSpeech.instances[0];
    expect(rec.lang).toBe("de-DE");

    act(() => rec.emit([{ t: "Wann wurde Viviana", final: false }]));
    await waitFor(() =>
      expect(document.querySelector(".voice-stage-live")?.textContent).toContain("Wann wurde Viviana"),
    );
    // Stage shows live text; composer text stays untouched while listening.
    expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("");

    act(() => rec.emit([{ t: "Wann wurde Viviana eingebürgert?", final: true }]));
    await waitFor(() =>
      expect(document.querySelector(".voice-stage-live")?.textContent).toContain("eingebürgert?"),
    );

    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(streamBodies).toHaveLength(1));
    const body = JSON.parse(streamBodies[0]);
    expect(body.query_language).toBe("de");
    expect(body.question).toContain("eingebürgert");

    await screen.findAllByText("Ihre Antwort auf Deutsch.");
    await waitFor(() => expect(spokenUtterances.length).toBeGreaterThanOrEqual(1));
    expect(spokenUtterances[0].lang).toBe("de-DE");
    expect(spokenUtterances[0].text).toContain("Ihre Antwort auf Deutsch.");
  });

  it("Română language chip pins recognition and answer/TTS language to Romanian", async () => {
    answerText = "A devenit cetățean german pe 14 iunie.";
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Voice language Română" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    expect(FakeChromeSpeech.instances[0].lang).toBe("ro-RO");
    expect(screen.getByText(/Listening · Română/)).toBeInTheDocument();

    act(() => FakeChromeSpeech.instances[0].emit([{ t: "Când a devenit cetățean german?", final: true }]));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await waitFor(() => expect(streamBodies).toHaveLength(1));
    expect(JSON.parse(streamBodies[0]).query_language).toBe("ro");
    await waitFor(() => expect(spokenUtterances.length).toBe(1));
    expect(spokenUtterances[0].lang).toBe("ro-RO");
  });

  it("review mode when Auto-send after dictation is turned off puts text in composer", async () => {
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("Auto-send after dictation"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emit([{ t: "Wo ist mein Reisepass?", final: true }]));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await waitFor(() =>
      expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("Wo ist mein Reisepass?"),
    );
    expect(streamBodies).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(streamBodies).toHaveLength(1));
  });

  it("hands-free loop restarts dictation after spoken answer ends; barge-in cancels speech", async () => {
    render(<ChatPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("Hands-free continue listening"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    enterSpeak();

    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emit([{ t: "Hallo DokTok bitte antworte kurz", final: true }]));
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await waitFor(() => expect(spokenUtterances.length).toBe(1));
    expect(FakeChromeSpeech.instances).toHaveLength(1);
    act(() => spokenUtterances[0].onend?.());
    await waitFor(() => expect(FakeChromeSpeech.instances.length).toBe(2), { timeout: 2500 });
    // Starting the new recognition stopped any ongoing speech (barge-in).
    expect(synthCancelCount).toBeGreaterThanOrEqual(1);
  });

  it("Write/Speak toggle switches modes and On-device toggle sets processLocally", async () => {
    render(<ChatPanel />);
    enterSpeak();
    expect(screen.getByRole("region", { name: "Voice mode" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Write" }));
    expect(screen.queryByRole("region", { name: "Voice mode" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Question")).toBeInTheDocument();
    enterSpeak();

    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("On-device voice only (processLocally)"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    expect(FakeChromeSpeech.instances[0].processLocally).toBe(true);
  });

  it("auto-sends dictated question only after 5s speech pause (#1301), not on shorter thinking pauses", async () => {
    vi.useFakeTimers();
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    expect(screen.getByRole("status").textContent).toContain("sends on pause");
    const rec = FakeChromeSpeech.instances[0];

    act(() => rec.emit([{ t: "Wann ist der nächste Termin?", final: true }]));
    act(() => { vi.advanceTimersByTime(2100); });
    expect(streamBodies).toHaveLength(0);
    expect(rec.stopped).toBe(0);
    act(() => { vi.advanceTimersByTime(2000); });
    expect(streamBodies).toHaveLength(0);
    expect(rec.stopped).toBe(0);

    act(() => { vi.advanceTimersByTime(1000); });
    expect(rec.stopped).toBe(1);
    await act(async () => {
      vi.advanceTimersByTime(20);
    });
    await vi.waitFor(() => expect(streamBodies).toHaveLength(1));
    expect(JSON.parse(streamBodies[0]).question).toBe("Wann ist der nächste Termin?");
  });

  it("silence pause fills composer instead of sending when Auto-send is off", async () => {
    vi.useFakeTimers();
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    fireEvent.click(screen.getByLabelText("Auto-send after dictation"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emit([{ t: "Wo ist mein Pass?", final: true }]));
    act(() => { vi.advanceTimersByTime(5200); });
    await act(async () => {
      vi.advanceTimersByTime(20);
    });

    expect(streamBodies).toHaveLength(0);
    expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("Wo ist mein Pass?");
  });

  it("manual Stop includes Chrome's trailing final result delivered before onend and sends once", async () => {
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    const rec = FakeChromeSpeech.instances[0];
    act(() => rec.emit([{ t: "Wann ist der", final: true }]));
    // Hold `end` like Chrome does while finalizing trailing results after stop().
    rec.stop = () => { rec.stopped++; };

    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    expect(streamBodies).toHaveLength(0);
    act(() => {
      rec.emit([{ t: "Wann ist der nächste Termin?", final: true }]);
      rec.onend?.();
    });
    await waitFor(() => expect(streamBodies).toHaveLength(1));
    expect(JSON.parse(streamBodies[0]).question).toBe("Wann ist der nächste Termin?");
    act(() => rec.onend?.());
    expect(streamBodies).toHaveLength(1);
  });

  it("shows error banner on microphone permission denial", async () => {
    render(<ChatPanel />);
    enterSpeak();
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    const rec = FakeChromeSpeech.instances[0];
    act(() => { rec.onerror?.({ error: "not-allowed" }); rec.onend?.(); });
    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      expect(alerts.some((a) => (a.textContent || "").toLowerCase().includes("microphone"))).toBe(true);
    });
  });
});

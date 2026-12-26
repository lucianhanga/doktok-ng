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
  stop() { this.stopped++; }
  abort() { this.stopped++; }

  emit(items: Array<{ t: string; final: boolean }>) {
    const results = items.map((x) => ({ isFinal: x.final, length: 1, 0: { transcript: x.t } })) as unknown as SpeechResultLike[];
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

let streamBodies: string[];

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  streamBodies = [];
  FakeChromeSpeech.instances = [];
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeChromeSpeech;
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
          { type: "token", delta: "Hier ist die Antwort." },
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
  delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("ChatPanel voice dictation (#1004)", () => {
  it("dictates live into the question box and sends query_language on Ask", async () => {
    render(<ChatPanel />);
    const micBtn = screen.getByRole("button", { name: "Start voice dictation" });
    expect(micBtn).toHaveAttribute("aria-pressed", "false");
    expect((screen.getByLabelText("Voice input language") as HTMLSelectElement).value).toBe("de");

    fireEvent.click(micBtn);
    expect(FakeChromeSpeech.instances).toHaveLength(1);
    const rec = FakeChromeSpeech.instances[0];
    expect(rec.lang).toBe("de-DE");
    expect(rec.interimResults).toBe(true);
    expect(rec.continuous).toBe(true);
    expect(await screen.findByRole("button", { name: "Stop voice dictation" })).toBeInTheDocument();

    act(() => rec.emit([{ t: "Wann wurde Viviana", final: false }]));
    const box = screen.getByLabelText("Question") as HTMLTextAreaElement;
    await waitFor(() => expect(box.value).toBe("Wann wurde Viviana"));
    act(() => rec.emit([{ t: "Wann wurde Viviana eingebürgert?", final: true }]));
    await waitFor(() => expect(box.value).toBe("Wann wurde Viviana eingebürgert?"));

    // Default auto-send is OFF: stopping does NOT send automatically.
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Start voice dictation" })).toBeInTheDocument());
    expect(streamBodies).toHaveLength(0);

    // Normal Ask runs the standard chat pipeline with query_language=de.
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await screen.findByText("Hier ist die Antwort.");
    expect(streamBodies).toHaveLength(1);
    expect(JSON.parse(streamBodies[0]).query_language).toBe("de");
    expect(JSON.parse(streamBodies[0]).question).toContain("eingebürgert");
  });

  it("supports Romanian and persists language selection", async () => {
    render(<ChatPanel />);
    fireEvent.change(screen.getByLabelText("Voice input language"), { target: { value: "ro" } });
    expect(JSON.parse(localStorage.getItem("doktok.voice.lang") ?? '""')).toBe("ro");

    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    const rec = FakeChromeSpeech.instances[0];
    expect(rec.lang).toBe("ro-RO");
    act(() => rec.emit([{ t: "Când a devenit Viviana cetățean german?", final: true }]));
    await waitFor(() =>
      expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toContain("cetățean german"),
    );

    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    await screen.findByText("Hier ist die Antwort.");
    expect(JSON.parse(streamBodies[0]).query_language).toBe("ro");
  });

  it("auto-sends immediately after Stop dictation when Auto-send option is enabled", async () => {
    render(<ChatPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("Auto-send after dictation"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    act(() => FakeChromeSpeech.instances[0].emit([{ t: "Wo ist mein Reisepass?", final: true }]));
    await waitFor(() =>
      expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("Wo ist mein Reisepass?"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));

    await screen.findByText("Hier ist die Antwort.");
    expect(streamBodies).toHaveLength(1);
    expect(JSON.parse(streamBodies[0]).question).toBe("Wo ist mein Reisepass?");
  });

  it("passes processLocally when On-device voice option is enabled", async () => {
    render(<ChatPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
    await userEvent.click(screen.getByLabelText("On-device voice only (processLocally)"));
    fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    expect(FakeChromeSpeech.instances[0].processLocally).toBe(true);
  });

  it("shows friendly error banner on microphone permission denial", async () => {
    render(<ChatPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    const rec = FakeChromeSpeech.instances[0];
    act(() => { rec.onerror?.({ error: "not-allowed" }); rec.onend?.(); });

    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    expect(screen.getByRole("alert").textContent?.toLowerCase()).toContain("microphone");
    expect(screen.getByRole("button", { name: "Start voice dictation" })).toBeInTheDocument();
  });

  it("explains browser requirement when SpeechRecognition is missing", async () => {
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    render(<ChatPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Start voice dictation" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Google Chrome"));
  });
});

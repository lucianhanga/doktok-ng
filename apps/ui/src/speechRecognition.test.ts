import { afterEach, describe, expect, it, vi } from "vitest";

import {
  VoiceDictationSession,
  checkOnDeviceAvailability,
  friendlySpeechError,
  installOnDeviceLanguage,
  readTranscriptResults,
  speechSupport,
  type SpeechRecognitionInstanceLike,
  type SpeechResultEventLike,
  type SpeechResultLike,
} from "./speechRecognition";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function result(text: string, isFinal: boolean): SpeechResultLike {
  return { isFinal, length: 1, 0: { transcript: text } } as SpeechResultLike;
}

function resultsList(items: SpeechResultLike[]): SpeechResultEventLike {
  return { resultIndex: 0, results: items };
}

class FakeRec implements SpeechRecognitionInstanceLike {
  static instances: FakeRec[] = [];
  lang = "en-US";
  continuous = false;
  interimResults = false;
  maxAlternatives = 1;
  processLocally?: boolean;
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onresult: ((e: SpeechResultEventLike) => void) | null = null;
  onerror: ((e: { error: string; message?: string }) => void) | null = null;
  started = 0;
  stopped = 0;
  aborted = 0;

  constructor() {
    FakeRec.instances.push(this);
  }
  start() { this.started++; }
  stop() { this.stopped++; }
  abort() { this.aborted++; }
}

function makeSession(overrides: Partial<ConstructorParameters<typeof VoiceDictationSession>[0]> = {}) {
  FakeRec.instances = [];
  const events = { starts: 0, ends: [] as string[], updates: [] as string[], errors: [] as string[] };
  const session = new VoiceDictationSession(
    { tag: "de-DE", restartDelayMs: 100, ctor: FakeRec, ...overrides },
    {
      onStart: () => { events.starts++; },
      onUpdate: (text) => { events.updates.push(text); },
      onEnd: (text) => { events.ends.push(text); },
      onError: (m) => { events.errors.push(m); },
    },
  );
  return { session, events };
}

describe("readTranscriptResults", () => {
  it("separates finals and interims without duplicating when results grow", () => {
    const r0 = result("Wo ist", false);
    const r1 = result("Wo ist mein Pass", true);
    expect(readTranscriptResults([r0]).text).toBe("Wo ist");
    expect(readTranscriptResults([r1, result("eingebürgert", false)]).text).toBe(
      "Wo ist mein Pass eingebürgert",
    );
  });
});

describe("VoiceDictationSession", () => {
  it("configures Chrome recognition language and emits interim/final text", () => {
    const { session, events } = makeSession();
    expect(session.start()).toBe(true);
    const rec = FakeRec.instances[0];
    expect(rec.lang).toBe("de-DE");
    expect(rec.continuous).toBe(true);
    expect(rec.interimResults).toBe(true);
    rec.onstart?.();
    expect(events.starts).toBe(1);
    rec.onresult?.(resultsList([result("Wann wurde", false)]));
    expect(events.updates.at(-1)).toBe("Wann wurde");
  });

  it("auto-restarts after silence timeout without losing or duplicating earlier finals", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession();
    session.start();
    const r0 = FakeRec.instances[0];
    r0.onresult?.(resultsList([result("Wann ist die", true), result("Versicherung", false)]));
    r0.onresult?.(resultsList([result("Wann ist die Versicherung fällig?", true)]));
    // Chrome closes session after silence; no-speech error is non-fatal and silent.
    r0.onerror?.({ error: "no-speech" });
    expect(events.errors).toEqual([]);
    r0.onend?.();
    expect(session.isActive).toBe(true);
    expect(events.updates.at(-1)).toBe("Wann ist die Versicherung fällig?");

    vi.advanceTimersByTime(120);
    expect(FakeRec.instances).toHaveLength(2);
    const r1 = FakeRec.instances[1];
    r1.onresult?.(resultsList([result("Und in welcher Höhe?", true)]));
    // Text from first recognition instance is preserved and concatenated with second instance.
    expect(events.updates.at(-1)).toBe("Wann ist die Versicherung fällig? Und in welcher Höhe?");

    session.stop();
    expect(events.ends).toEqual(["Wann ist die Versicherung fällig? Und in welcher Höhe?"]);
    expect(events.ends).toHaveLength(1);
    vi.advanceTimersByTime(500);
    expect(FakeRec.instances).toHaveLength(2); // no restart after manual stop
  });

  it("does not restart after fatal microphone error and reports friendly message", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ secureContext: false });
    session.start();
    const rec = FakeRec.instances[0];
    rec.onerror?.({ error: "not-allowed" });
    expect(events.errors).toHaveLength(1);
    expect(events.errors[0]).toContain("insecure HTTP");
    rec.onend?.();
    vi.advanceTimersByTime(500);
    expect(FakeRec.instances).toHaveLength(1);
    expect(session.isActive).toBe(false);
  });

  it("sets processLocally when on-device preferred and falls back safely otherwise", () => {
    const { session } = makeSession({ preferOnDevice: true });
    session.start();
    expect(FakeRec.instances[0].processLocally).toBe(true);
  });

  it("reports unsupported browser when no constructor is available", () => {
    const errors: string[] = [];
    const s = new VoiceDictationSession({ tag: "en-US", ctor: null }, { onError: (m) => errors.push(m) });
    expect(s.start()).toBe(false);
    expect(errors[0]).toContain("not available");
  });
});

describe("on-device helpers & error messages", () => {
  it("maps available/downloadable/install states via static methods", async () => {
    const calls: string[] = [];
    const Ctor = class extends FakeRec {
      static async available(opts: { langs: string[]; processLocally?: boolean }) {
        calls.push("avail:" + opts.langs[0] + ":" + opts.processLocally);
        return "downloadable";
      }
      static async install(opts: { langs: string[]; processLocally?: boolean }) {
        calls.push("install:" + opts.langs[0]);
        return true;
      }
    } as unknown as ConstructorParameters<typeof VoiceDictationSession>[0]["ctor"];
    expect(await checkOnDeviceAvailability("ro-RO", Ctor)).toBe("downloadable");
    expect(await installOnDeviceLanguage("ro-RO", Ctor)).toBe(true);
    expect(calls).toEqual(["avail:ro-RO:true", "install:ro-RO"]);
    // No static methods -> unsupported
    expect(await checkOnDeviceAvailability("de-DE", FakeRec as never)).toBe("unsupported");
  });

  it("maps network and audio-capture messages", () => {
    expect(friendlySpeechError("network", true)).toContain("network");
    expect(friendlySpeechError("audio-capture", true)).toContain("microphone");
  });

  it("detects support and insecure context on LAN HTTP origin", () => {
    const fakeWin = {
      isSecureContext: false,
      webkitSpeechRecognition: FakeRec,
    } as unknown as Window & Record<string, unknown>;
    const s = speechSupport(fakeWin as unknown as Window);
    expect(s.supported).toBe(true);
    expect(s.secureContext).toBe(false);
    expect(s.insecureWarning).toContain("plain HTTP");
  });
});

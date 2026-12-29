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
  const events = { starts: 0, ends: [] as string[], reasons: [] as string[], updates: [] as string[], errors: [] as string[] };
  const session = new VoiceDictationSession(
    { tag: "de-DE", restartDelayMs: 100, ctor: FakeRec, ...overrides },
    {
      onStart: () => { events.starts++; },
      onUpdate: (text) => { events.updates.push(text); },
      onEnd: (text, reason) => { events.ends.push(text); events.reasons.push(reason); },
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
    expect(events.ends).toEqual([]); // onEnd waits for recognition `end`
    r1.onend?.();
    expect(events.ends).toEqual(["Wann ist die Versicherung fällig? Und in welcher Höhe?"]);
    expect(events.reasons).toEqual(["stop"]);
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

describe("VoiceDictationSession silenceAutoStopMs", () => {
  it("stops once with final text after quiet period and not before while updates arrive", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    rec.onstart?.();

    rec.onresult?.(resultsList([result("Guten", false)]));
    vi.advanceTimersByTime(700);
    expect(events.ends).toEqual([]);
    rec.onresult?.(resultsList([result("Guten Tag", true)]));
    vi.advanceTimersByTime(999);
    expect(events.ends).toEqual([]);
    expect(rec.stopped).toBe(0);

    vi.advanceTimersByTime(1);
    expect(rec.stopped).toBe(1);
    expect(session.isActive).toBe(false);
    rec.onend?.();
    expect(events.ends).toEqual(["Guten Tag"]);
    expect(events.reasons).toEqual(["natural"]);

    vi.advanceTimersByTime(3000);
    expect(events.ends).toEqual(["Guten Tag"]);
    expect(FakeRec.instances).toHaveLength(1);
  });

  it("includes current interim text in onEnd when silence expires", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Wann ist", true), result("der Termin", false)]));
    vi.advanceTimersByTime(1000);
    expect(rec.stopped).toBe(1);
    rec.onend?.();
    expect(events.ends).toEqual(["Wann ist der Termin"]);
    expect(events.reasons).toEqual(["natural"]);
  });

  it("does not fire onEnd while new transcript activity keeps arriving", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Eins", false)]));
    vi.advanceTimersByTime(800);
    rec.onresult?.(resultsList([result("Eins zwei", false)]));
    vi.advanceTimersByTime(800);
    rec.onresult?.(resultsList([result("Eins zwei drei", true)]));
    vi.advanceTimersByTime(800);
    expect(events.ends).toEqual([]);
    expect(rec.stopped).toBe(0);

    vi.advanceTimersByTime(200);
    rec.onend?.();
    expect(events.ends).toEqual(["Eins zwei drei"]);
  });

  it("still expires on identical repeated heartbeat onresult events", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    const payload = resultsList([result("Guten Tag", true)]);
    rec.onresult?.(payload);
    vi.advanceTimersByTime(400);
    rec.onresult?.(payload);
    vi.advanceTimersByTime(400);
    rec.onresult?.(payload);
    vi.advanceTimersByTime(199);
    expect(events.ends).toEqual([]);
    vi.advanceTimersByTime(1);
    rec.onend?.();
    expect(events.ends).toEqual(["Guten Tag"]);
    expect(rec.stopped).toBe(1);
  });

  it("does not stop or emit onEnd when silence expires with empty transcript", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    vi.advanceTimersByTime(5000);
    expect(rec.stopped).toBe(0);
    expect(events.ends).toEqual([]);
    expect(session.isActive).toBe(true);

    rec.onend?.();
    vi.advanceTimersByTime(120);
    expect(FakeRec.instances.length).toBe(2);
    expect(events.ends).toEqual([]);
  });

  it("cancels pending silence timer on abort, stop and dispose", () => {
    vi.useFakeTimers();
    for (const mode of ["abort", "stop", "dispose"] as const) {
      const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
      session.start();
      const rec = FakeRec.instances.at(-1)!;
      rec.onresult?.(resultsList([result("Hallo", true)]));
      vi.advanceTimersByTime(500);
      if (mode === "abort") session.abort();
      else if (mode === "stop") session.stop();
      else session.dispose();
      if (mode === "stop") rec.onend?.();
      const snapshot = [...events.ends];
      vi.advanceTimersByTime(5000);
      expect(events.ends).toEqual(snapshot);
      expect(events.ends).toEqual(["Hallo"]);
    }
  });

  it("clears silence timer on fatal error", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Hallo", true)]));
    rec.onerror?.({ error: "not-allowed" });
    rec.onend?.();
    vi.advanceTimersByTime(5000);
    expect(rec.stopped).toBe(0);
    expect(events.ends).toEqual(["Hallo"]);
  });

  it("preserves continuous auto-restart behavior when silenceAutoStopMs is not set", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession();
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Weiter sprechen", true)]));
    vi.advanceTimersByTime(5000);
    expect(events.ends).toEqual([]);
    expect(rec.stopped).toBe(0);
    expect(session.isActive).toBe(true);

    rec.onend?.();
    vi.advanceTimersByTime(120);
    expect(FakeRec.instances).toHaveLength(2);
    expect(events.ends).toEqual([]);
  });
});

describe("VoiceDictationSession end reasons (#1196)", () => {
  it("abort and dispose emit onEnd once with reason abort and ignore later events", () => {
    for (const mode of ["abort", "dispose"] as const) {
      const { session, events } = makeSession();
      session.start();
      const rec = FakeRec.instances.at(-1)!;
      rec.onresult?.(resultsList([result("Partial speech", true)]));
      if (mode === "abort") session.abort();
      else session.dispose();
      expect(events.ends).toEqual(["Partial speech"]);
      expect(events.reasons).toEqual(["abort"]);
      rec.onresult?.(resultsList([result("Late words", true)]));
      rec.onend?.();
      session.abort();
      expect(events.ends).toEqual(["Partial speech"]);
      expect(events.reasons).toEqual(["abort"]);
    }
  });

  it("manual stop defaults to reason stop while explicit natural stop reports natural", () => {
    const manual = makeSession();
    manual.session.start();
    manual.session.start();
    const mrec = FakeRec.instances.at(-1)!;
    manual.session.stop();
    mrec.onend?.();
    expect(manual.events.reasons).toEqual(["stop"]);

    const silenced = makeSession();
    silenced.session.start();
    const srec = FakeRec.instances.at(-1)!;
    silenced.session.stop("natural");
    srec.onend?.();
    expect(silenced.events.reasons).toEqual(["natural"]);
  });
});

describe("VoiceDictationSession trailing finals & stop fallback (#1197)", () => {
  it("accepts trailing final onresult between stop() and onend and emits full text once with stop reason", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession();
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Erster Teil", true)]));
    session.stop("stop");
    expect(events.ends).toEqual([]);
    // Chrome delivers trailing finalization after stop() but before end.
    rec.onresult?.(resultsList([result("Erster Teil und letzte Worte", true)]));
    expect(events.updates.at(-1)).toBe("Erster Teil und letzte Worte");
    rec.onend?.();
    expect(events.ends).toEqual(["Erster Teil und letzte Worte"]);
    expect(events.reasons).toEqual(["stop"]);

    // Anything after onend is ignored; fallback timer never double-emits.
    rec.onresult?.(resultsList([result("Too late", true)]));
    rec.onend?.();
    vi.advanceTimersByTime(5000);
    expect(events.ends).toEqual(["Erster Teil und letzte Worte"]);
  });

  it("silence auto-stop passes natural reason when trailing final arrives after stop", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession({ silenceAutoStopMs: 1000 });
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Vor dem Stopp", true)]));
    vi.advanceTimersByTime(1000);
    expect(rec.stopped).toBe(1);
    rec.onresult?.(resultsList([result("Vor dem Stopp fertig", true)]));
    rec.onend?.();
    expect(events.ends).toEqual(["Vor dem Stopp fertig"]);
    expect(events.reasons).toEqual(["natural"]);
  });

  it("safety fallback timer emits onEnd after 1200ms if onend never arrives, exactly once", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession();
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Ohne Ende", true)]));
    session.stop("stop");
    vi.advanceTimersByTime(1199);
    expect(events.ends).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(events.ends).toEqual(["Ohne Ende"]);
    expect(events.reasons).toEqual(["stop"]);
    rec.onend?.();
    vi.advanceTimersByTime(5000);
    expect(events.ends).toHaveLength(1);
  });

  it("abort during stopping cancels fallback timer, emits abort once and ignores trailing results", () => {
    vi.useFakeTimers();
    const { session, events } = makeSession();
    session.start();
    const rec = FakeRec.instances[0];
    rec.onresult?.(resultsList([result("Anfang", true)]));
    session.stop("stop");
    session.abort();
    expect(events.ends).toEqual(["Anfang"]);
    expect(events.reasons).toEqual(["abort"]);
    rec.onresult?.(resultsList([result("Anfang spaet", true)]));
    rec.onend?.();
    vi.advanceTimersByTime(5000);
    expect(events.ends).toEqual(["Anfang"]);
    expect(events.reasons).toEqual(["abort"]);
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

function resultWithAlts(primary: string, alts: string[], isFinal: boolean): SpeechResultLike {
  const r: Record<number | string, unknown> = { isFinal, length: 1 + alts.length, 0: { transcript: primary } };
  alts.forEach((a, i) => {
    r[i + 1] = { transcript: a };
  });
  return r as unknown as SpeechResultLike;
}

describe("ASR alternatives", () => {
  it("readTranscriptResults collects r[1]/r[2] from final results only, deduped, cap 8", () => {
    const r0 = resultWithAlts("hangar", ["Hanga", "Hanga aus"], true);
    const r0WithExtra = { ...r0, length: 4, 3: { transcript: "third alt ignored" } } as SpeechResultLike;
    const r1 = resultWithAlts("interim x", ["interim alt"], false);
    const r2 = resultWithAlts("Cotirlea", ["Cotirleaa"], true);
    const parsed = readTranscriptResults([r0WithExtra, r1, r2]);
    expect(parsed.finalText).toBe("hangar Cotirlea");
    expect(parsed.interimText).toBe("interim x");
    expect(parsed.text).toBe("hangar Cotirlea interim x");
    expect(parsed.alternatives).toEqual(["Hanga", "Hanga aus", "Cotirleaa"]);

    const many = Array.from({ length: 6 }, (_, i) => resultWithAlts(`w${i}`, [`a${i}x`, `a${i}y`], true));
    expect(readTranscriptResults(many).alternatives).toHaveLength(8);
  });

  it("session sets maxAlternatives=3 and accumulates final alternatives across restarts and reset", () => {
    vi.useFakeTimers();
    const { session } = makeSession();
    expect(session.getAlternatives()).toEqual([]);
    session.start();
    const r0 = FakeRec.instances[0];
    expect(r0.maxAlternatives).toBe(3);
    r0.onresult?.(resultsList([resultWithAlts("mein hangar", ["mein Hanga", "mein Hangar"], true)]));
    expect(session.getAlternatives()).toEqual(["mein Hanga", "mein Hangar"]);
    r0.onend?.();
    vi.advanceTimersByTime(150);
    const r1 = FakeRec.instances[1];
    r1.onresult?.(resultsList([resultWithAlts("aus München", ["bei München"], true)]));
    expect(session.getAlternatives()).toEqual(["mein Hanga", "mein Hangar", "bei München"]);
    session.stop("stop");
    r1.onend?.();
    expect(session.getAlternatives()).toEqual(["mein Hanga", "mein Hangar", "bei München"]);
    session.start();
    expect(session.getAlternatives()).toEqual([]);
  });
});

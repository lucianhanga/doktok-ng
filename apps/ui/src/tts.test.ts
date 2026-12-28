import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanTextForSpeech, findVoiceForLang, speakAnswerAloud, stopSpeaking, type TtsLike } from "./tts";

function voice(lang: string, name = lang, localService = false): SpeechSynthesisVoice {
  return { lang, name, localService } as SpeechSynthesisVoice;
}

function fakeSynth(initialVoices: SpeechSynthesisVoice[] = [
  voice("de-DE", "Anna DE"),
  voice("en-US", "Samantha EN"),
  voice("ro-RO", "Ioana RO"),
]) {
  const spoken: SpeechSynthesisUtterance[] = [];
  let voices = initialVoices;
  const listeners = new Set<() => void>();
  const obj = {
    spoken,
    cancelCount: 0,
    speak(u: SpeechSynthesisUtterance) {
      spoken.push(u);
    },
    cancel() {
      obj.cancelCount++;
    },
    getVoices() {
      return voices;
    },
    addEventListener(type: "voiceschanged", listener: () => void) {
      if (type === "voiceschanged") listeners.add(listener);
    },
    removeEventListener(type: "voiceschanged", listener: () => void) {
      if (type === "voiceschanged") listeners.delete(listener);
    },
    setVoices(next: SpeechSynthesisVoice[]) {
      voices = next;
    },
    dispatchVoicesChanged() {
      for (const l of [...listeners]) l();
    },
    listenerCount() {
      return listeners.size;
    },
  };
  return obj;
}

function stubUtterance() {
  vi.stubGlobal("SpeechSynthesisUtterance", class {
    text: string;
    lang = "";
    rate = 1;
    voice: SpeechSynthesisVoice | null = null;
    onend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(t: string) { this.text = t; }
  });
}

afterEach(() => {
  stopSpeaking();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("tts helpers (Option E read-aloud)", () => {
  it("strips citation brackets and markdown so speech is natural", () => {
    const cleaned = cleanTextForSpeech("**Antwort** ist **14. Juni** [1] [2, 5]. Siehe `pass.pdf` auf https://x.test/a.");
    expect(cleaned).not.toContain("[1]");
    expect(cleaned).not.toContain("*");
    expect(cleaned).not.toContain("https://");
    expect(cleaned).toContain("14. Juni");
  });

  it("findVoiceForLang matches exact tag before prefix, normalizes underscores, handles ro", () => {
    const austrian = voice("de-AT", "Austrian");
    const german = voice("de-DE", "Standard");
    expect(findVoiceForLang([austrian, german], "de")).toBe(german);
    expect(findVoiceForLang([voice("de_DE", "Underscore")], "de")).toMatchObject({ name: "Underscore" });
    expect(findVoiceForLang([voice("ro-MD"), voice("ro-RO", "Romanian")], "ro")).toMatchObject({ name: "Romanian" });
    expect(findVoiceForLang([voice("fr-FR")], "de")).toBeUndefined();
  });

  it("speaks in the requested language tag and sets explicit matching voice", () => {
    stubUtterance();
    const s = fakeSynth();
    expect(speakAnswerAloud("Antwort [1].", "de", undefined, s)).toBe(true);
    expect(s.cancelCount).toBeGreaterThanOrEqual(1);
    expect(s.spoken[0].lang).toBe("de-DE");
    expect((s.spoken[0].voice as unknown as { name?: string })?.name).toBe("Anna DE");

    speakAnswerAloud("Răspuns.", "ro", undefined, s);
    expect(s.spoken[1].lang).toBe("ro-RO");
    expect((s.spoken[1].voice as unknown as { name?: string })?.name).toBe("Ioana RO");

    speakAnswerAloud("Answer.", "en", undefined, s);
    expect(s.spoken[2].lang).toBe("en-US");
    expect(s.spoken[2].voice).not.toBeNull();
    stopSpeaking(s);
    expect(s.cancelCount).toBe(4);
  });

  it("waits for voiceschanged when voices load asynchronously and speaks matched voice", () => {
    stubUtterance();
    vi.useFakeTimers();
    const s = fakeSynth([]);
    const onEnd = vi.fn();
    expect(speakAnswerAloud("Hallo Welt", "de", onEnd, s, { voicesTimeoutMs: 1000 })).toBe(true);
    expect(s.spoken).toHaveLength(0);
    expect(s.listenerCount()).toBe(1);

    s.setVoices([voice("en-US", "Samantha"), voice("de_DE", "Anna DE")]);
    s.dispatchVoicesChanged();

    expect(s.spoken).toHaveLength(1);
    expect(s.spoken[0].text).toBe("Hallo Welt");
    expect(s.spoken[0].lang).toBe("de-DE");
    expect((s.spoken[0].voice as unknown as { name?: string })?.name).toBe("Anna DE");
    expect(s.listenerCount()).toBe(0);

    vi.advanceTimersByTime(2000);
    expect(s.spoken).toHaveLength(1);
    expect(onEnd).not.toHaveBeenCalled();
    s.spoken[0].onend?.(new Event("end") as unknown as SpeechSynthesisEvent);
    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  it("never speaks with default voice when target voice is unavailable; calls onUnavailable and onEnd once", () => {
    stubUtterance();
    vi.useFakeTimers();
    const s = fakeSynth([]);
    const onEnd = vi.fn();
    const onUnavailable = vi.fn();

    expect(speakAnswerAloud("Guten Tag [2]", "de", onEnd, s, { onUnavailable, voicesTimeoutMs: 1500 })).toBe(true);
    s.setVoices([voice("en-US", "Samantha")]);
    s.dispatchVoicesChanged();
    expect(s.spoken).toHaveLength(0);
    expect(onUnavailable).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1500);
    expect(s.spoken).toHaveLength(0);
    expect(onUnavailable).toHaveBeenCalledTimes(1);
    expect(onUnavailable).toHaveBeenCalledWith("Guten Tag");
    expect(onEnd).toHaveBeenCalledTimes(1);
    expect(s.listenerCount()).toBe(0);

    vi.advanceTimersByTime(5000);
    s.dispatchVoicesChanged();
    expect(s.spoken).toHaveLength(0);
    expect(onUnavailable).toHaveBeenCalledTimes(1);
    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  it("stopSpeaking cancels pending delayed speak and removes listener", () => {
    stubUtterance();
    vi.useFakeTimers();
    const s = fakeSynth([]);
    const onEnd = vi.fn();
    const onUnavailable = vi.fn();

    speakAnswerAloud("Warte kurz", "de", onEnd, s, { onUnavailable, voicesTimeoutMs: 500 });
    expect(s.listenerCount()).toBe(1);
    stopSpeaking(s);
    expect(s.listenerCount()).toBe(0);

    s.setVoices([voice("de-DE", "Anna")]);
    s.dispatchVoicesChanged();
    vi.advanceTimersByTime(2000);
    expect(s.spoken).toHaveLength(0);
    expect(onEnd).not.toHaveBeenCalled();
    expect(onUnavailable).not.toHaveBeenCalled();
  });

  it("stopSpeaking without synth argument also cancels pending delayed speak", () => {
    stubUtterance();
    vi.useFakeTimers();
    const s = fakeSynth([]);
    speakAnswerAloud("Warte", "de", undefined, s, { voicesTimeoutMs: 500 });
    stopSpeaking();
    s.setVoices([voice("de-DE", "Anna")]);
    vi.advanceTimersByTime(2000);
    s.dispatchVoicesChanged();
    expect(s.spoken).toHaveLength(0);
  });

  it("barge-in: newer speakAnswerAloud cancels older pending delayed speak", () => {
    stubUtterance();
    vi.useFakeTimers();
    const s = fakeSynth([]);
    speakAnswerAloud("Erste Antwort", "de", undefined, s, { voicesTimeoutMs: 1000 });
    expect(s.listenerCount()).toBe(1);
    speakAnswerAloud("Zweite Antwort", "ro", undefined, s, { voicesTimeoutMs: 1000 });
    expect(s.listenerCount()).toBe(1);

    s.setVoices([voice("de-DE", "Anna"), voice("ro-RO", "Ioana")]);
    s.dispatchVoicesChanged();
    vi.advanceTimersByTime(2000);
    expect(s.spoken).toHaveLength(1);
    expect(s.spoken[0].text).toBe("Zweite Antwort");
    expect(s.spoken[0].lang).toBe("ro-RO");
  });

  it("falls back to chaining onvoiceschanged when addEventListener is unavailable", () => {
    stubUtterance();
    const base = fakeSynth([]);
    let voices: SpeechSynthesisVoice[] = [];
    const prevHandler = vi.fn();
    const s: TtsLike & { emit: () => void } = {
      speak: (u) => base.speak(u),
      cancel: () => base.cancel(),
      getVoices: () => voices,
      onvoiceschanged: prevHandler,
      emit() {
        (s.onvoiceschanged as ((ev?: Event) => unknown) | null)?.call(s, new Event("voiceschanged"));
      },
    };
    expect(speakAnswerAloud("Hallo", "de", undefined, s)).toBe(true);
    expect(typeof s.onvoiceschanged).toBe("function");
    expect(s.onvoiceschanged).not.toBe(prevHandler);

    voices = [voice("de-DE", "Anna")];
    s.emit();
    expect(prevHandler).toHaveBeenCalledTimes(1);
    expect(base.spoken).toHaveLength(1);
    expect(s.onvoiceschanged).toBe(prevHandler);
  });

  it("returns false for empty text or missing synthesis", () => {
    vi.stubGlobal("SpeechSynthesisUtterance", undefined);
    expect(speakAnswerAloud("   ", "en")).toBe(false);
    vi.unstubAllGlobals();
    stubUtterance();
    const s = fakeSynth();
    expect(speakAnswerAloud("   ", "en", undefined, s)).toBe(false);
  });
});

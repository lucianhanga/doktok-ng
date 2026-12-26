import { describe, expect, it, vi } from "vitest";

import { cleanTextForSpeech, speakAnswerAloud, stopSpeaking, type TtsLike } from "./tts";

function fakeSynth(): TtsLike & { spoken: SpeechSynthesisUtterance[]; cancelCount: number } {
  const spoken: SpeechSynthesisUtterance[] = [];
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
      return [
        { lang: "de-DE", name: "Anna DE" } as SpeechSynthesisVoice,
        { lang: "en-US", name: "Samantha EN" } as SpeechSynthesisVoice,
        { lang: "ro-RO", name: "Ioana RO" } as SpeechSynthesisVoice,
      ] as SpeechSynthesisVoice[];
    },
  };
  return obj;
}

describe("tts helpers (Option E read-aloud)", () => {
  it("strips citation brackets and markdown so speech is natural", () => {
    const cleaned = cleanTextForSpeech("**Antwort** ist **14. Juni** [1] [2, 5]. Siehe `pass.pdf` auf https://x.test/a.");
    expect(cleaned).not.toContain("[1]");
    expect(cleaned).not.toContain("*");
    expect(cleaned).not.toContain("https://");
    expect(cleaned).toContain("14. Juni");
  });

  it("speaks in the requested language tag and picks matching voice", () => {
    vi.stubGlobal("SpeechSynthesisUtterance", class {
      text: string;
      lang = "";
      rate = 1;
      voice: SpeechSynthesisVoice | null = null;
      onend: (() => void) | null = null;
      onerror: (() => void) | null = null;
      constructor(t: string) { this.text = t; }
    });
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
    stopSpeaking(s);
    expect(s.cancelCount).toBe(4);
    vi.unstubAllGlobals();
  });

  it("returns false for empty text or missing synthesis", () => {
    vi.stubGlobal("SpeechSynthesisUtterance", undefined);
    expect(speakAnswerAloud("   ", "en")).toBe(false);
    vi.unstubAllGlobals();
  });
});

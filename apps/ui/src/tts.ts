// Browser speech synthesis (Web Speech API speechSynthesis) helpers for Option E voice mode.
// Reads answers aloud in the language of the answer (de-DE / en-US / ro-RO).

import { tagForCode, type VoiceLangCode } from "./speechRecognition";

/** Strip inline citation markers like [1] / [1, 2] and markdown syntax so TTS reads naturally. */
export function cleanTextForSpeech(text: string, maxChars = 3000): string {
  let s = text || "";
  s = s.replace(/\[\s*\d+(?:\s*,\s*\d+)*\s*\]/g, " ");
  s = s.replace(/https?:\/\/\S+/g, " ");
  s = s.replace(/[`*_#~>|]/g, " ");
  s = s.replace(/^\s*[-+]\s+/gm, "");
  s = s.replace(/\s+/g, " ").trim();
  if (s.length <= maxChars) return s;
  const slice = s.slice(0, maxChars);
  const lastStop = Math.max(slice.lastIndexOf("."), slice.lastIndexOf("!"), slice.lastIndexOf("?"));
  return lastStop > maxChars * 0.5 ? slice.slice(0, lastStop + 1) : slice;
}

export interface TtsLike {
  speak(utterance: SpeechSynthesisUtterance): void;
  cancel(): void;
  getVoices(): SpeechSynthesisVoice[];
  addEventListener?(type: "voiceschanged", listener: () => void): void;
  removeEventListener?(type: "voiceschanged", listener: () => void): void;
  onvoiceschanged?: SpeechSynthesis["onvoiceschanged"];
}

export interface SpeakOptions {
  onUnavailable?: (text: string) => void;
  voicesTimeoutMs?: number;
}

const DEFAULT_VOICES_TIMEOUT_MS = 1500;
let speakGeneration = 0;
let cancelPendingSpeak: (() => void) | null = null;

function normalizeLangTag(value: string | undefined): string {
  return (value ?? "").toLowerCase().replace(/_/g, "-");
}

function preferVoice(candidates: SpeechSynthesisVoice[]): SpeechSynthesisVoice | undefined {
  if (candidates.length === 0) return undefined;
  return (
    candidates.find(
      (v) => v.localService || /google|natural|enhanced|premium/i.test(v.name ?? ""),
    ) ?? candidates[0]
  );
}

/** Pick an explicit voice for `lang`: exact BCP-47 tag first, then language prefix (handles de_DE). */
export function findVoiceForLang(
  voices: SpeechSynthesisVoice[],
  lang: VoiceLangCode,
): SpeechSynthesisVoice | undefined {
  const list = voices ?? [];
  const targetTag = tagForCode(lang).toLowerCase();
  const exact = preferVoice(list.filter((v) => normalizeLangTag(v.lang) === targetTag));
  if (exact) return exact;
  return preferVoice(
    list.filter((v) => {
      const vl = normalizeLangTag(v.lang);
      return vl === lang || vl.startsWith(`${lang}-`);
    }),
  );
}

export function stopSpeaking(synth?: TtsLike): void {
  speakGeneration += 1;
  cancelPendingSpeak?.();
  cancelPendingSpeak = null;
  const s = synth ?? (typeof window !== "undefined" ? window.speechSynthesis : undefined);
  if (!s) return;
  try {
    s.cancel();
  } catch {
    /* ignore */
  }
}

/**
 * Speak `text` in `lang` using an explicitly matched voice.
 * Returns `true` when speech started immediately or is scheduled while waiting for `voiceschanged`
 * (bounded by `opts.voicesTimeoutMs`, default 1500 ms). Never speaks with an unmatched default voice:
 * if no matching voice arrives, `opts.onUnavailable(clean)` and `onEnd()` fire instead.
 */
export function speakAnswerAloud(
  text: string,
  lang: VoiceLangCode,
  onEnd?: () => void,
  synth?: TtsLike,
  opts?: SpeakOptions,
): boolean {
  const clean = cleanTextForSpeech(text);
  if (!clean) return false;
  const s = synth ?? (typeof window !== "undefined" ? window.speechSynthesis : undefined);
  if (!s || typeof SpeechSynthesisUtterance === "undefined") return false;

  speakGeneration += 1;
  const gen = speakGeneration;
  cancelPendingSpeak?.();
  cancelPendingSpeak = null;

  const speakWithVoice = (voice: SpeechSynthesisVoice) => {
    const u = new SpeechSynthesisUtterance(clean);
    u.voice = voice;
    u.lang = tagForCode(lang);
    u.rate = 1.0;
    let ended = false;
    const finish = () => {
      if (ended) return;
      ended = true;
      if (gen === speakGeneration) onEnd?.();
    };
    u.onend = finish;
    u.onerror = finish;
    s.speak(u);
  };

  const findMatch = () => findVoiceForLang(s.getVoices() ?? [], lang);

  try {
    s.cancel(); // barge-in: never queue overlapping spoken answers
    const immediate = findMatch();
    if (immediate) {
      speakWithVoice(immediate);
      return true;
    }

    let done = false;
    let usingListener = false;
    let prevVoicesChanged: SpeechSynthesis["onvoiceschanged"] = null;
    const chainedVoicesChanged = (ev: Event) => {
      prevVoicesChanged?.call(s as unknown as SpeechSynthesis, ev);
      checkAgain(true);
    };

    const cleanup = () => {
      clearTimeout(timer);
      if (usingListener && typeof s.removeEventListener === "function") {
        s.removeEventListener("voiceschanged", checkAgainFromEvent);
      } else if (!usingListener && s.onvoiceschanged === chainedVoicesChanged) {
        s.onvoiceschanged = prevVoicesChanged;
      }
      if (cancelPendingSpeak === cancelPending) cancelPendingSpeak = null;
    };

    const cancelPending = () => {
      if (done) return;
      done = true;
      cleanup();
    };

    const finishUnavailable = () => {
      if (done) return;
      done = true;
      cleanup();
      if (gen !== speakGeneration) return;
      opts?.onUnavailable?.(clean);
      onEnd?.();
    };

    function checkAgain(fromEvent: boolean): void {
      if (done) return;
      if (gen !== speakGeneration) {
        cancelPending();
        return;
      }
      const match = findMatch();
      if (match) {
        done = true;
        cleanup();
        try {
          speakWithVoice(match);
        } catch {
          if (gen === speakGeneration) onEnd?.();
        }
        return;
      }
      if (!fromEvent) finishUnavailable();
    }

    function checkAgainFromEvent(): void {
      checkAgain(true);
    }

    const timer = setTimeout(() => checkAgain(false), opts?.voicesTimeoutMs ?? DEFAULT_VOICES_TIMEOUT_MS);
    cancelPendingSpeak = cancelPending;
    if (typeof s.addEventListener === "function") {
      usingListener = true;
      s.addEventListener("voiceschanged", checkAgainFromEvent);
    } else {
      usingListener = false;
      prevVoicesChanged = s.onvoiceschanged ?? null;
      s.onvoiceschanged = chainedVoicesChanged;
    }
    return true;
  } catch {
    return false;
  }
}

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
}

export function stopSpeaking(synth?: TtsLike): void {
  const s = synth ?? (typeof window !== "undefined" ? window.speechSynthesis : undefined);
  if (!s) return;
  try {
    s.cancel();
  } catch {
    /* ignore */
  }
}

export function speakAnswerAloud(
  text: string,
  lang: VoiceLangCode,
  onEnd?: () => void,
  synth?: TtsLike,
): boolean {
  const s = synth ?? (typeof window !== "undefined" ? window.speechSynthesis : undefined);
  if (!s || typeof SpeechSynthesisUtterance === "undefined") return false;
  const clean = cleanTextForSpeech(text);
  if (!clean) return false;
  try {
    s.cancel(); // barge-in: never queue overlapping spoken answers
    const u = new SpeechSynthesisUtterance(clean);
    u.lang = tagForCode(lang);
    u.rate = 1.0;
    const voices = s.getVoices() ?? [];
    const prefix = lang;
    const match =
      voices.find((v) => v.lang?.toLowerCase().startsWith(prefix)) ??
      voices.find((v) => v.lang?.toLowerCase().replace("_", "-").startsWith(lang));
    if (match) u.voice = match;
    u.onend = () => {
      onEnd?.();
    };
    u.onerror = () => {
      onEnd?.();
    };
    s.speak(u);
    return true;
  } catch {
    return false;
  }
}

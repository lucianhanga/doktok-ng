// Chrome Web Speech API (SpeechRecognition / webkitSpeechRecognition) wrapper (#1004).
// Pure helpers + injectable session class so unit tests can drive transcripts/errors/restarts
// with fake recognition instances (jsdom does not ship SpeechRecognition).

export type VoiceLangCode = "de" | "en" | "ro";

export interface VoiceLanguage {
  code: VoiceLangCode;
  tag: string; // BCP-47 tag passed to recognition.lang
  label: string; // Native display label
  short: string; // Compact badge text
}

export const VOICE_LANGUAGES: readonly VoiceLanguage[] = [
  { code: "de", tag: "de-DE", label: "Deutsch", short: "DE" },
  { code: "en", tag: "en-US", label: "English", short: "EN" },
  { code: "ro", tag: "ro-RO", label: "Română", short: "RO" },
] as const;

export function tagForCode(code: VoiceLangCode): string {
  return VOICE_LANGUAGES.find((l) => l.code === code)?.tag ?? "de-DE";
}

export function isVoiceLangCode(v: unknown): v is VoiceLangCode {
  return v === "de" || v === "en" || v === "ro";
}

export function labelForLangCode(code: VoiceLangCode): string {
  return VOICE_LANGUAGES.find((l) => l.code === code)?.label ?? "Deutsch";
}

// ---- Minimal Web Speech API structural types (DOM lib omits SpeechRecognition) ----

export interface SpeechAlternativeLike {
  readonly transcript: string;
  readonly confidence?: number;
}

export interface SpeechResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  readonly [index: number]: SpeechAlternativeLike;
}

export interface SpeechResultEventLike {
  readonly resultIndex: number;
  readonly results: ArrayLike<SpeechResultLike>;
}

export interface SpeechErrorEventLike {
  readonly error: string;
  readonly message?: string;
}

export interface SpeechRecognitionInstanceLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  processLocally?: boolean;
  onstart: (() => void) | null;
  onend: (() => void) | null;
  onresult: ((event: SpeechResultEventLike) => void) | null;
  onerror: ((event: SpeechErrorEventLike) => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

export interface SpeechRecognitionStaticLike {
  new (): SpeechRecognitionInstanceLike;
  available?: (options: {
    langs: string[];
    processLocally?: boolean;
  }) => Promise<string>;
  install?: (options: {
    langs: string[];
    processLocally?: boolean;
  }) => Promise<boolean>;
}

export type OnDeviceStatus =
  | "available"
  | "downloadable"
  | "downloading"
  | "unavailable"
  | "unsupported";

export function getSpeechRecognitionConstructor(
  win?: (Window & Record<string, unknown>) | undefined,
): SpeechRecognitionStaticLike | null {
  const w =
    win ??
    (typeof window !== "undefined"
      ? (window as unknown as Window & Record<string, unknown>)
      : undefined);
  if (!w) return null;
  const ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
  return typeof ctor === "function" ? (ctor as unknown as SpeechRecognitionStaticLike) : null;
}

export interface SpeechSupport {
  supported: boolean;
  secureContext: boolean;
  insecureWarning: string | null;
}

export function speechSupport(win?: Window): SpeechSupport {
  const ctor = getSpeechRecognitionConstructor(
    win as (Window & Record<string, unknown>) | undefined,
  );
  const secureContext = win ? Boolean(win.isSecureContext) : true;
  return {
    supported: ctor !== null,
    secureContext,
    insecureWarning:
      !secureContext && typeof window !== "undefined"
        ? "This page is on plain HTTP. Chrome may block voice recognition on insecure origins — use HTTPS or localhost (or Chrome's unsafely-treat-insecure-origin-as-secure flag for this LAN address)."
        : null,
  };
}

// ---- Pure transcript reader (iterates full session results — idempotent, never duplicates) ----

function joinClean(...parts: string[]): string {
  return parts
    .map((p) => p.trim())
    .filter(Boolean)
    .join(" ");
}

export function readTranscriptResults(results: ArrayLike<SpeechResultLike>): {
  finalText: string;
  interimText: string;
  text: string;
  alternatives: string[];
} {
  const finals: string[] = [];
  const interims: string[] = [];
  const alternatives: string[] = [];
  for (let i = 0; i < results.length; i++) {
    const r = results[i];
    if (!r) continue;
    const t = (r[0]?.transcript ?? "").trim();
    if (r.isFinal && t) {
      for (let j = 1; j < Math.min(r.length, 3); j++) {
        const alt = (r[j]?.transcript ?? "").trim();
        if (alt && !alternatives.includes(alt)) alternatives.push(alt);
        if (alternatives.length >= 8) break;
      }
    }
    if (!t) continue;
    if (r.isFinal) finals.push(t);
    else interims.push(t);
  }
  const finalText = joinClean(...finals);
  const interimText = joinClean(...interims);
  return { finalText, interimText, text: joinClean(finalText, interimText), alternatives: alternatives.slice(0, 8) };
}

// ---- Error & privacy mapping ----

const FATAL_ERROR_CODES = new Set([
  "not-allowed",
  "service-not-allowed",
  "audio-capture",
  "language-not-supported",
  "bad-grammar",
]);

export function isFatalSpeechError(code: string): boolean {
  // `network` can be transient for cloud-backed Chrome sessions; treat single network error as
  // non-restarting to avoid hammering a down service, but report a clear message.
  return FATAL_ERROR_CODES.has(code) || code === "network";
}

export function friendlySpeechError(code: string, secureContext: boolean): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      if (!secureContext) {
        return "Microphone blocked by Chrome on this insecure HTTP origin. Open DokTok via HTTPS or localhost (or enable chrome://flags/#unsafely-treat-insecure-origin-as-secure for this address), or allow microphone access in the address bar.";
      }
      return "Microphone permission denied. Click the lock/tune icon in Chrome's address bar and allow Microphone for this site.";
    case "audio-capture":
      return "No microphone was detected. Connect a microphone or check your system input device, then try again.";
    case "network":
      return "Chrome's speech recognition service could not be reached (network error). Default Chrome recognition uses network; try On-device mode in options if a language pack is installed, or check internet connection.";
    case "language-not-supported":
      return "This voice language is not supported by Chrome's speech service (or its on-device pack is missing). Choose Deutsch, English or Română, or turn off On-device only.";
    case "no-speech":
      return "No speech was heard. Speak closer to the microphone and try again.";
    default:
      return `Voice recognition stopped (${code || "unknown error"}). You can edit the text in the box and press Ask.`;
  }
}

export async function checkOnDeviceAvailability(
  tag: string,
  ctor: SpeechRecognitionStaticLike | null = getSpeechRecognitionConstructor(),
): Promise<OnDeviceStatus> {
  if (!ctor || typeof ctor.available !== "function") return "unsupported";
  try {
    const s = await ctor.available({ langs: [tag], processLocally: true });
    if (s === "available" || s === "downloadable" || s === "downloading" || s === "unavailable") {
      return s;
    }
    return "unavailable";
  } catch {
    return "unavailable";
  }
}

export async function installOnDeviceLanguage(
  tag: string,
  ctor: SpeechRecognitionStaticLike | null = getSpeechRecognitionConstructor(),
): Promise<boolean> {
  if (!ctor || typeof ctor.install !== "function") return false;
  try {
    return await ctor.install({ langs: [tag], processLocally: true });
  } catch {
    return false;
  }
}

// ---- Continuous dictation session with auto-restart and duplicate-free accumulation ----

export type DictationEndReason = "natural" | "stop" | "abort";

export interface DictationCallbacks {
  onStart?: () => void;
  onUpdate?: (fullText: string, interimText: string) => void;
  onEnd?: (finalText: string, reason: DictationEndReason) => void;
  onError?: (message: string, code: string) => void;
}

export interface DictationOptions {
  tag: string;
  preferOnDevice?: boolean;
  continuous?: boolean;
  autoRestart?: boolean;
  restartDelayMs?: number;
  silenceAutoStopMs?: number;
  stopFallbackMs?: number;
  ctor?: SpeechRecognitionStaticLike | null;
  secureContext?: boolean;
}

export class VoiceDictationSession {
  private readonly opts: DictationOptions;
  private readonly cb: DictationCallbacks;
  private rec: SpeechRecognitionInstanceLike | null = null;
  private restartTimer: ReturnType<typeof setTimeout> | null = null;
  private silenceTimer: ReturnType<typeof setTimeout> | null = null;
  private stopFallbackTimer: ReturnType<typeof setTimeout> | null = null;
  private lastHeardText = "";
  private committedBase = "";
  private instanceFinal = "";
  private committedAlternatives: string[] = [];
  private instanceAlternatives: string[] = [];
  private currentInterim = "";
  private wantActive = false;
  private stopping = false;
  private fatalError = false;
  private endEmitted = false;
  private endReason: DictationEndReason = "stop";

  constructor(opts: DictationOptions, cb: DictationCallbacks) {
    this.opts = opts;
    this.cb = cb;
  }

  get isActive(): boolean {
    return this.wantActive;
  }

  private fullText(): string {
    return joinClean(this.committedBase, this.instanceFinal, this.currentInterim);
  }

  getAlternatives(): string[] {
    const out: string[] = [];
    for (const a of [...this.committedAlternatives, ...this.instanceAlternatives]) {
      if (a && !out.includes(a)) out.push(a);
      if (out.length >= 8) break;
    }
    return out;
  }

  start(): boolean {
    if (this.wantActive || this.stopping) return true;
    const Ctor = this.opts.ctor !== undefined ? this.opts.ctor : getSpeechRecognitionConstructor();
    if (!Ctor) {
      this.cb.onError?.(
        "Voice recognition is not available in this browser. Open DokTok in Chrome (or Edge) to use dictation.",
        "unsupported-browser",
      );
      return false;
    }
    this.clearStopFallbackTimer();
    this.committedBase = "";
    this.instanceFinal = "";
    this.committedAlternatives = [];
    this.instanceAlternatives = [];
    this.currentInterim = "";
    this.lastHeardText = "";
    this.wantActive = true;
    this.stopping = false;
    this.fatalError = false;
    this.endEmitted = false;
    this.endReason = "stop";
    return this.spawn();
  }

  private spawn(): boolean {
    const Ctor = this.opts.ctor !== undefined ? this.opts.ctor : getSpeechRecognitionConstructor();
    if (!Ctor) return false;
    const rec = new Ctor();
    rec.lang = this.opts.tag;
    rec.continuous = this.opts.continuous ?? true;
    rec.interimResults = true;
    rec.maxAlternatives = 3;
    if (this.opts.preferOnDevice) {
      try {
        rec.processLocally = true;
      } catch {
        /* older implementations without processLocally: fall back to browser default */
      }
    }

    rec.onstart = () => {
      if (this.wantActive) {
        this.scheduleSilenceTimer();
        this.cb.onStart?.();
      }
    };

    rec.onresult = (ev: SpeechResultEventLike) => {
      // While `stopping`, Chrome delivers its trailing final results before `onend`; keep folding
      // them in. Once aborted or ended (`endEmitted` / neither active nor stopping) ignore all input.
      if (this.endEmitted || (!this.wantActive && !this.stopping)) return;
      const parsed = readTranscriptResults(ev.results);
      this.instanceFinal = parsed.finalText;
      this.instanceAlternatives = parsed.alternatives;
      this.currentInterim = parsed.interimText;
      const full = this.fullText();
      if (full !== this.lastHeardText) {
        this.lastHeardText = full;
        if (this.wantActive && !this.stopping) this.scheduleSilenceTimer();
      }
      this.cb.onUpdate?.(full, this.currentInterim);
    };

    rec.onerror = (ev: SpeechErrorEventLike) => {
      const code = ev.error || "unknown";
      if (!this.wantActive || code === "aborted") return; // manual stop/abort already handled
      if (code === "no-speech") return; // silence timeout: Chrome fires onend next, we auto-restart
      if (isFatalSpeechError(code)) {
        this.fatalError = true;
        this.wantActive = false;
        this.clearRestartTimer();
        this.clearSilenceTimer();
        const msg = friendlySpeechError(
          code,
          this.opts.secureContext ?? (typeof window !== "undefined" ? window.isSecureContext : true),
        );
        this.cb.onError?.(msg, code);
      }
    };

    rec.onend = () => {
      this.clearSilenceTimer();
      if (this.endEmitted) return;
      if (this.fatalError) {
        this.stopping = false;
        this.clearStopFallbackTimer();
        this.emitEndOnce("abort");
        return;
      }
      if (!this.wantActive) {
        this.finishStop();
        return;
      }
      // Chrome closed the session on silence while user still wants dictation: fold this
      // instance's finals into committedBase before starting a fresh instance (whose results
      // array restarts at index 0), so earlier words are never lost or duplicated.
      this.committedBase = joinClean(this.committedBase, this.instanceFinal);
      this.committedAlternatives = [...this.committedAlternatives, ...this.instanceAlternatives]
        .filter((v, i, arr) => arr.indexOf(v) === i)
        .slice(0, 8);
      this.instanceFinal = "";
      this.instanceAlternatives = [];
      this.currentInterim = "";
      this.cb.onUpdate?.(this.fullText(), "");

      if (this.opts.autoRestart === false) {
        this.wantActive = false;
        this.emitEndOnce("natural");
        return;
      }
      this.clearRestartTimer();
      this.restartTimer = setTimeout(() => {
        this.restartTimer = null;
        if (this.wantActive && !this.fatalError) this.spawn();
      }, this.opts.restartDelayMs ?? 250);
    };

    this.rec = rec;
    try {
      rec.start();
      this.scheduleSilenceTimer();
      return true;
    } catch {
      // InvalidStateError can happen if start() races an internal browser transition; retry once on tick.
      this.restartTimer = setTimeout(() => {
        if (this.wantActive && !this.fatalError) {
          try {
            rec.start();
          } catch {
            this.wantActive = false;
            this.emitEndOnce("abort");
          }
        }
      }, this.opts.restartDelayMs ?? 250);
      return true;
    }
  }

  private clearRestartTimer(): void {
    if (this.restartTimer !== null) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
  }

  private clearSilenceTimer(): void {
    if (this.silenceTimer !== null) {
      clearTimeout(this.silenceTimer);
      this.silenceTimer = null;
    }
  }

  private clearStopFallbackTimer(): void {
    if (this.stopFallbackTimer !== null) {
      clearTimeout(this.stopFallbackTimer);
      this.stopFallbackTimer = null;
    }
  }

  private scheduleSilenceTimer(): void {
    this.clearSilenceTimer();
    const ms = this.opts.silenceAutoStopMs;
    if (!ms || ms <= 0 || !this.wantActive || this.stopping || this.fatalError) return;
    this.silenceTimer = setTimeout(() => {
      this.silenceTimer = null;
      if (!this.wantActive || this.fatalError) return;
      if (this.fullText().trim()) this.stop("natural");
    }, ms);
  }

  private emitEndOnce(reason: DictationEndReason): void {
    if (this.endEmitted) return;
    this.endEmitted = true;
    this.cb.onEnd?.(this.fullText(), reason);
  }

  private finishStop(): void {
    if (this.endEmitted) return;
    this.stopping = false;
    this.clearStopFallbackTimer();
    this.clearSilenceTimer();
    this.clearRestartTimer();
    this.emitEndOnce(this.endReason === "abort" ? "stop" : this.endReason);
  }

  /** Stop audio capture; onEnd fires on recognition `end` (or a safety fallback timeout) so Chrome's
   * trailing final results are included. `reason` is preserved for the caller's auto-send policy. */
  stop(reason: "stop" | "natural" = "stop"): void {
    this.clearSilenceTimer();
    this.clearRestartTimer();
    if (this.endEmitted || !this.wantActive) return;
    this.wantActive = false;
    this.stopping = true;
    this.endReason = reason;
    try {
      this.rec?.stop();
    } catch {
      /* already stopped */
    }
    if (this.stopping && !this.endEmitted) {
      this.clearStopFallbackTimer();
      this.stopFallbackTimer = setTimeout(() => {
        this.stopFallbackTimer = null;
        this.finishStop();
      }, this.opts.stopFallbackMs ?? 1200);
    }
  }

  /** Abort immediately without waiting for final results. Emits onEnd("abort") once synchronously
   * and suppresses all later results/end events so callers see instant, side-effect-free cleanup. */
  abort(): void {
    this.clearSilenceTimer();
    this.clearRestartTimer();
    this.clearStopFallbackTimer();
    this.wantActive = false;
    this.stopping = false;
    this.emitEndOnce("abort");
    try {
      this.rec?.abort();
    } catch {
      /* already aborted */
    }
  }

  dispose(): void {
    this.abort();
    this.rec = null;
  }
}

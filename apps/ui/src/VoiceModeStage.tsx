import type { JSX } from "react";

import { labelForLangCode, type VoiceLangCode } from "./speechRecognition";

export interface VoiceModeStageProps {
  lang: VoiceLangCode;
  listening: boolean;
  phase: "listening" | "thinking" | "answering" | "idle";
  liveText: string;
  interimText: string;
  lastAnswer: string;
  disabled?: boolean;
  typeInstead: boolean;
  ttsEnabled: boolean;
  handsFree: boolean;
  onToggleVoice: () => void;
  onSelectLang: (code: VoiceLangCode) => void;
  onToggleTypeInstead: () => void;
  onTtsChange: (enabled: boolean) => void;
  onHandsFreeChange: (enabled: boolean) => void;
}

export function VoiceModeStage(props: VoiceModeStageProps): JSX.Element {
  const langLabel = labelForLangCode(props.lang);

  let statusText: string;
  if (props.listening || props.phase === "listening") {
    statusText = `Listening · ${langLabel}`;
  } else if (props.phase === "thinking") {
    statusText = "Searching & thinking…";
  } else if (props.phase === "answering") {
    statusText = "Answering…";
  } else {
    statusText = `Ready — click orb to speak in ${langLabel}`;
  }

  // Derive committed final words vs trailing interim words for clean final/italic rendering.
  let finalPart = props.liveText;
  if (
    props.interimText &&
    props.liveText.endsWith(props.interimText) &&
    props.liveText.length >= props.interimText.length
  ) {
    finalPart = props.liveText.slice(0, props.liveText.length - props.interimText.length).trim();
  }

  let liveBody: JSX.Element;
  if (props.listening || props.phase === "listening") {
    liveBody =
      finalPart || props.interimText ? (
        <>
          {finalPart}
          {finalPart && props.interimText ? " " : ""}
          {props.interimText ? <em>{props.interimText}</em> : null}
        </>
      ) : (
        <em>Speak now…</em>
      );
  } else if (props.phase !== "idle") {
    liveBody = props.lastAnswer ? (
      <em>{props.lastAnswer}</em>
    ) : (
      <em>Working on your question…</em>
    );
  } else if (props.lastAnswer) {
    liveBody = <em>{props.lastAnswer}</em>;
  } else {
    liveBody = (
      <em>
        Speak a question in {langLabel} — it is sent to normal Chat with Documents.
      </em>
    );
  }

  return (
    <div className="voice-stage-card" role="region" aria-label="Voice mode">
      <div className="voice-stage-top">
        <div className="voice-lang-chips" role="group" aria-label="Voice dictation language">
          {(
            [
              { code: "de", short: "DE", label: "Deutsch" },
              { code: "en", short: "EN", label: "English" },
              { code: "ro", short: "RO", label: "Română" },
            ] as const
          ).map((l) => (
            <button
              key={l.code}
              type="button"
              className={`voice-lang-chip${props.lang === l.code ? " active" : ""}`}
              aria-pressed={props.lang === l.code}
              aria-label={`Voice language ${l.label}`}
              disabled={props.listening}
              onClick={() => props.onSelectLang(l.code)}
            >
              {l.short}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="kg-ctrl-btn voice-type-btn"
          onClick={props.onToggleTypeInstead}
          aria-pressed={props.typeInstead}
        >
          {props.typeInstead ? "Hide text input" : "Type instead"}
        </button>
      </div>

      <div className="voice-orb-wrap">
        <button
          type="button"
          className={`voice-orb${props.listening ? " is-on" : ""}`}
          aria-label={props.listening ? "Stop voice dictation" : "Start voice dictation"}
          aria-pressed={props.listening}
          disabled={props.disabled && !props.listening}
          onClick={props.onToggleVoice}
          title={
            props.listening
              ? "Stop and send question"
              : `Speak your question in ${langLabel}`
          }
        >
          {props.listening ? (
            <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
              <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />
            </svg>
          ) : (
            <svg
              width="30"
              height="30"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <rect x="9" y="2" width="6" height="12" rx="3" />
              <path d="M5 10a7 7 0 0 0 14 0M12 19v3" />
            </svg>
          )}
        </button>
      </div>

      <div className="voice-stage-status" role="status" aria-live="polite">
        {statusText}
      </div>
      <div className="voice-stage-live">{liveBody}</div>

      <div className="voice-stage-toggles">
        <label>
          <input
            type="checkbox"
            checked={props.ttsEnabled}
            onChange={(e) => props.onTtsChange(e.target.checked)}
          />
          <span>Read answers aloud</span>
        </label>
        <label>
          <input
            type="checkbox"
            checked={props.handsFree}
            onChange={(e) => props.onHandsFreeChange(e.target.checked)}
          />
          <span>Hands-free continue listening</span>
        </label>
      </div>
    </div>
  );
}

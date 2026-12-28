export function NarrationToggleButton({
  narrating,
  onStop,
  onNarrate,
  className = "chat-narr-toggle-btn",
}: {
  narrating: boolean;
  onStop: () => void;
  onNarrate: () => void;
  className?: string;
}) {
  if (narrating) {
    return (
      <button
        type="button"
        className={className}
        aria-label="Stop narration"
        title="Stop narration"
        onClick={onStop}
      >
        <svg width="12" height="12" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />
        </svg>{" "}
        Stop
      </button>
    );
  }
  return (
    <button
      type="button"
      className={className}
      aria-label="Narrate again"
      title="Read the last answer aloud"
      onClick={onNarrate}
    >
      🔊 Narrate again
    </button>
  );
}

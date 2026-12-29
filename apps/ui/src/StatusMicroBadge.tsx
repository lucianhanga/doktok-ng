import { useEffect, useState, type MouseEvent } from "react";

import type { documentHealth } from "./documentsHealth";

type HealthTone = ReturnType<typeof documentHealth>["tone"];

const TONE_COLORS: Record<Exclude<HealthTone, "neutral">, string> = {
  ready: "#22c55e",
  processing: "#3b82f6",
  failed: "#ef4444",
  attention: "#f97316",
};

export function statusDotColor(tone: HealthTone, label: string): string {
  if (tone !== "neutral") return TONE_COLORS[tone];
  return label === "Duplicate" ? "#f59e0b" : "#94a3b8";
}

export function StatusMicroBadge({
  label,
  tone,
  describedBy,
}: {
  label: string;
  tone: HealthTone;
  describedBy?: string;
}) {
  const [bubbleOpen, setBubbleOpen] = useState(false);

  useEffect(() => {
    if (!bubbleOpen) return undefined;
    const timer = setTimeout(() => setBubbleOpen(false), 2400);
    return () => clearTimeout(timer);
  }, [bubbleOpen]);

  function handleClick(e: MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    e.preventDefault();
    setBubbleOpen((v) => !v);
  }

  return (
    <button
      type="button"
      className="status-micro"
      title={label}
      aria-label={`Status: ${label}`}
      aria-describedby={describedBy}
      aria-expanded={bubbleOpen}
      onClick={handleClick}
      onKeyDown={(e) => {
        if (e.key === "Escape") setBubbleOpen(false);
      }}
    >
      <span
        className="status-micro-dot"
        style={{ backgroundColor: statusDotColor(tone, label) }}
        aria-hidden="true"
      />
      {label}
      {bubbleOpen && (
        <span className="status-micro-bubble" role="status">
          {label}
        </span>
      )}
    </button>
  );
}

export interface HairlineProgressProps {
  frac: number;
  color: string;
  tooltip: string;
  dashed?: boolean;
  breathe?: boolean;
  testId?: string;
  className?: string;
}

/**
 * Ultra-spartan hairline progress indicator (#1064): pure line only — no text, no icons.
 * Exact numbers live only in the hover/focus tooltip and aria-label.
 */
export function HairlineProgress({
  frac,
  color,
  tooltip,
  dashed = false,
  breathe = false,
  testId,
  className,
}: HairlineProgressProps) {
  const pct = Math.max(0, Math.min(100, Math.round(frac * 100)));
  return (
    <div
      className={className ? `ph-track ${className}` : "ph-track"}
      role="progressbar"
      tabIndex={0}
      aria-label={tooltip}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
      title={tooltip}
      data-testid={testId}
    >
      <span
        className={`ph-line${breathe ? " ph-breathe" : ""}`}
        data-testid={testId ? `${testId}-fill` : undefined}
        style={{
          width: `${pct}%`,
          backgroundColor: dashed ? "transparent" : color,
          backgroundImage: dashed
            ? `repeating-linear-gradient(90deg, ${color} 0 6px, transparent 6px 11px)`
            : undefined,
        }}
      />
    </div>
  );
}

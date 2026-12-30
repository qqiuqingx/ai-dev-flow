import type { RunStatus } from "../api/types";
import { statusLabel } from "../utils/format";

interface StatusBadgeProps {
  status: RunStatus | string;
  compact?: boolean;
  showDot?: boolean;
}

const TONE_MAP: Record<string, string> = {
  QUEUED: "tone-slate",
  RUNNING: "tone-blue",
  WAITING_DECOMPOSE_CONFIRM: "tone-amber",
  WAITING_NEXT_STEP: "tone-amber",
  WAITING_HUMAN: "tone-amber",
  AUTO_PASSED: "tone-green",
  MERGED: "tone-violet",
  REJECTED: "tone-rose",
  FAILED: "tone-red",
  CANCELLED: "tone-gray",
};

export function StatusBadge({ status, compact = false, showDot = true }: StatusBadgeProps) {
  const tone = TONE_MAP[status] ?? "tone-slate";
  const isRunning = status === "RUNNING";
  return (
    <span className={`badge status-badge ${tone} ${compact ? "badge-compact" : ""}`}>
      {showDot && (
        <span className={`status-dot ${isRunning ? "status-dot-pulse" : ""}`} aria-hidden="true" />
      )}
      {statusLabel(status)}
    </span>
  );
}

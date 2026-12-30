import { useState } from "react";
import type { HumanAction } from "../api/types";
import { ACTION_LABELS, formatDateTime } from "../utils/format";
import { IconChevronDown, IconChevronRight, IconClock } from "./Icons";

interface HumanActionsPanelProps {
  actions: HumanAction[];
}

export function HumanActionsPanel({ actions }: HumanActionsPanelProps) {
  const [open, setOpen] = useState(false);
  if (actions.length === 0) return null;
  const sorted = [...actions].sort((a, b) => b.id - a.id);

  return (
    <section className="card human-history-card">
      <button
        type="button"
        className="collapse-head"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        <span className="collapse-title">
          {open ? <IconChevronDown size={15} /> : <IconChevronRight size={15} />}
          <IconClock size={15} />
          人工操作记录
          <span className="badge tone-slate badge-compact">{actions.length}</span>
        </span>
        <span className="muted small">{open ? "收起" : "展开查看决策时间线"}</span>
      </button>
      {open && (
        <div className="timeline-list">
          {sorted.map((action) => (
            <div className="timeline-item" key={action.id}>
              <div className="timeline-dot" />
              <div className="timeline-content">
                <div className="timeline-head">
                  <strong>{ACTION_LABELS[action.action] ?? action.action}</strong>
                  <span className="badge tone-slate badge-compact">
                    第 {action.iteration} 轮
                  </span>
                  <span className="muted small">{formatDateTime(action.created_at)}</span>
                </div>
                {action.comment && <p className="timeline-comment">{action.comment}</p>}
                {action.payload && Object.keys(action.payload).length > 0 && (
                  <div className="timeline-payload">
                    {Object.entries(action.payload).map(([key, value]) => (
                      <span className="meta-chip" key={key}>
                        {key}:{" "}
                        {typeof value === "string"
                          ? value
                          : JSON.stringify(value).slice(0, 120)}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

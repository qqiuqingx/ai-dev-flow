import { useState } from "react";
import { IconPlus, IconTrash } from "./Icons";

interface EnvEditorProps {
  initialValue: Record<string, string>;
  onChange: (next: Record<string, string>) => void;
  disabled?: boolean;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  addLabel?: string;
}

interface Row {
  key: string;
  value: string;
}

export function EnvEditor({
  initialValue,
  onChange,
  disabled = false,
  keyPlaceholder = "变量名，如 JAVA_HOME",
  valuePlaceholder = "变量值",
  addLabel = "添加变量",
}: EnvEditorProps) {
  const [rows, setRows] = useState<Row[]>(() =>
    Object.entries(initialValue).map(([key, value]) => ({ key, value })),
  );

  const emit = (nextRows: Row[]) => {
    setRows(nextRows);
    const next: Record<string, string> = {};
    for (const row of nextRows) {
      const trimmed = row.key.trim();
      if (trimmed) next[trimmed] = row.value;
    }
    onChange(next);
  };

  return (
    <div className="env-editor">
      {rows.length === 0 && <span className="muted small">暂无环境变量</span>}
      {rows.map((row, index) => (
        <div className="env-row" key={index}>
          <input
            type="text"
            placeholder={keyPlaceholder}
            value={row.key}
            disabled={disabled}
            onChange={(event) => {
              const next = rows.map((item, idx) =>
                idx === index ? { ...item, key: event.target.value } : item,
              );
              emit(next);
            }}
          />
          <input
            type="text"
            placeholder={valuePlaceholder}
            value={row.value}
            disabled={disabled}
            onChange={(event) => {
              const next = rows.map((item, idx) =>
                idx === index ? { ...item, value: event.target.value } : item,
              );
              emit(next);
            }}
          />
          <button
            type="button"
            className="icon-btn danger"
            disabled={disabled}
            onClick={() => emit(rows.filter((_, idx) => idx !== index))}
            aria-label="删除环境变量"
          >
            <IconTrash size={14} />
          </button>
        </div>
      ))}
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        disabled={disabled}
        onClick={() => emit([...rows, { key: "", value: "" }])}
      >
        <IconPlus size={13} /> {addLabel}
      </button>
    </div>
  );
}

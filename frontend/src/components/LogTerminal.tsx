import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  describeError,
  getStepLogs,
  stepLogStreamUrl,
} from "../api/client";
import type { LogLine, StepSummary, StreamType } from "../api/types";
import {
  formatClock,
  stageLabel,
  stepStatusLabel,
} from "../utils/format";
import {
  IconAlert,
  IconDownload,
  IconRefresh,
  IconSpinner,
} from "./Icons";

interface LogTerminalProps {
  runId: string;
  steps: StepSummary[];
  selectedStepId: string | null;
  onSelectStepId: (stepId: string) => void;
}

type ConnectionState =
  | "idle"
  | "connecting"
  | "reconnecting"
  | "live"
  | "historical"
  | "done"
  | "error";

const CONNECTION_LABELS: Record<ConnectionState, string> = {
  idle: "未选择节点",
  connecting: "连接中",
  reconnecting: "重连中",
  live: "实时推流",
  historical: "加载历史日志",
  done: "已结束",
  error: "加载失败",
};

function renderHighlighted(text: string, keyword: string): ReactNode {
  const trimmed = keyword.trim();
  if (!trimmed) return text;
  const lowerText = text.toLowerCase();
  const lowerKeyword = trimmed.toLowerCase();
  const parts: ReactNode[] = [];
  let cursor = 0;
  let matchIndex = lowerText.indexOf(lowerKeyword, cursor);
  let key = 0;
  while (matchIndex !== -1) {
    if (matchIndex > cursor) {
      parts.push(text.slice(cursor, matchIndex));
    }
    parts.push(
      <mark key={`hl-${key}`} className="log-highlight">
        {text.slice(matchIndex, matchIndex + trimmed.length)}
      </mark>,
    );
    key += 1;
    cursor = matchIndex + trimmed.length;
    matchIndex = lowerText.indexOf(lowerKeyword, cursor);
  }
  if (cursor < text.length) {
    parts.push(text.slice(cursor));
  }
  return parts.length > 0 ? parts : text;
}

export function LogTerminal({
  runId,
  steps,
  selectedStepId,
  onSelectStepId,
}: LogTerminalProps) {
  const step = steps.find((item) => item.id === selectedStepId) ?? null;
  const stepId = step?.id ?? null;
  const stepStatus = step?.status ?? null;

  const [lines, setLines] = useState<LogLine[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const [finalStatus, setFinalStatus] = useState<string | null>(null);
  const [streamFilter, setStreamFilter] = useState<"all" | StreamType>("all");
  const [levelFilter, setLevelFilter] = useState<"all" | "info" | "warning" | "error">(
    "all",
  );
  const [keywordInput, setKeywordInput] = useState("");
  const [currentMatch, setCurrentMatch] = useState(0);
  const [autoScroll, setAutoScroll] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);

  const lastSeqRef = useRef(0);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const lineRefs = useRef<Map<number, HTMLDivElement>>(new Map());

  useEffect(() => {
    setLines([]);
    setError(null);
    setFinalStatus(null);
    setCurrentMatch(0);
    lineRefs.current.clear();
    lastSeqRef.current = 0;
    setLoading(false);
    if (!stepId || !stepStatus || !step) {
      setConnection("idle");
      return;
    }

    let cancelled = false;
    let source: EventSource | null = null;
    let retryTimer: number | undefined;
    const active = stepStatus === "RUNNING" || stepStatus === "PENDING";

    if (active) {
      setConnection("connecting");

      const connect = () => {
        if (cancelled) return;
        try {
          source = new EventSource(stepLogStreamUrl(runId, stepId, lastSeqRef.current));
        } catch {
          setConnection("error");
          return;
        }
        source.onopen = () => {
          if (!cancelled) setConnection("live");
        };
        source.addEventListener("log", (event) => {
          if (cancelled) return;
          try {
            const line = JSON.parse((event as MessageEvent<string>).data) as LogLine;
            if (line.seq <= lastSeqRef.current) return;
            lastSeqRef.current = line.seq;
            setLines((prev) => [...prev, line]);
            setConnection("live");
          } catch {
            // 忽略无法解析的单条日志事件
          }
        });
        source.addEventListener("heartbeat", () => {
          if (!cancelled) setConnection("live");
        });
        source.addEventListener("done", (event) => {
          if (cancelled) return;
          try {
            const data = JSON.parse((event as MessageEvent<string>).data) as {
              status?: string;
            };
            if (data.status) setFinalStatus(data.status);
          } catch {
            // ignore
          }
          setConnection("done");
          source?.close();
        });
        source.onerror = () => {
          if (cancelled) return;
          source?.close();
          setConnection("reconnecting");
          retryTimer = window.setTimeout(connect, 1500);
        };
      };

      connect();
    } else {
      setConnection("historical");
      setLoading(true);
      const loadHistory = async () => {
        try {
          let fromSeq = 0;
          let collected: LogLine[] = [];
          let hasMore = true;
          let guard = 0;
          while (hasMore && guard < 100) {
            const data = await getStepLogs(runId, stepId, {
              from_seq: fromSeq,
              limit: 5000,
            });
            if (cancelled) return;
            collected = collected.concat(data.lines);
            fromSeq = data.next_seq;
            hasMore = data.has_more;
            guard += 1;
          }
          if (cancelled) return;
          lastSeqRef.current =
            collected.length > 0 ? collected[collected.length - 1].seq : 0;
          setLines(collected);
          setFinalStatus(stepStatus);
          setConnection("done");
        } catch (err) {
          if (cancelled) return;
          setError(describeError(err));
          setConnection("error");
        } finally {
          if (!cancelled) setLoading(false);
        }
      };
      void loadHistory();
    }

    return () => {
      cancelled = true;
      if (source) source.close();
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
    };
  }, [runId, stepId, stepStatus, reloadKey]);

  const baseLines = useMemo(
    () =>
      lines.filter((line) => {
        if (streamFilter !== "all" && line.stream !== streamFilter) return false;
        if (
          levelFilter !== "all" &&
          (line.level || "info").toLowerCase() !== levelFilter
        ) {
          return false;
        }
        return true;
      }),
    [lines, streamFilter, levelFilter],
  );

  const trimmedKeyword = keywordInput.trim().toLowerCase();

  const matches = useMemo(() => {
    if (!trimmedKeyword) return [] as { seq: number; index: number }[];
    const hits: { seq: number; index: number }[] = [];
    for (const line of baseLines) {
      const lower = line.text.toLowerCase();
      let cursor = 0;
      let occurrence = 0;
      let position = lower.indexOf(trimmedKeyword, cursor);
      while (position !== -1) {
        occurrence += 1;
        hits.push({ seq: line.seq, index: occurrence });
        cursor = position + trimmedKeyword.length;
        position = lower.indexOf(trimmedKeyword, cursor);
      }
    }
    return hits;
  }, [baseLines, trimmedKeyword]);

  const filteredLines = useMemo(() => {
    if (!trimmedKeyword) return baseLines;
    return baseLines.filter((line) =>
      line.text.toLowerCase().includes(trimmedKeyword),
    );
  }, [baseLines, trimmedKeyword]);

  useEffect(() => {
    if (matches.length === 0) {
      if (currentMatch !== 0) setCurrentMatch(0);
    } else if (currentMatch >= matches.length) {
      setCurrentMatch(matches.length - 1);
    }
  }, [matches.length, currentMatch]);

  const safeMatchIndex =
    matches.length === 0 ? 0 : Math.min(currentMatch, matches.length - 1);
  const focusedSeq =
    trimmedKeyword && matches.length > 0 ? matches[safeMatchIndex]?.seq ?? null : null;

  useEffect(() => {
    if (autoScroll && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [filteredLines, autoScroll]);

  useEffect(() => {
    if (focusedSeq === null) return;
    const element = lineRefs.current.get(focusedSeq);
    if (element) {
      element.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [focusedSeq]);

  const jumpMatch = (delta: number) => {
    if (matches.length === 0) return;
    setAutoScroll(false);
    setCurrentMatch(
      (prev) => (Math.min(prev, matches.length - 1) + delta + matches.length) % matches.length,
    );
  };

  const handleDownload = () => {
    if (!step) return;
    const content = lines
      .map((line) => `[${line.ts}] [${line.stream}/${line.level}] ${line.text}`)
      .join("\n");
    const blob = new Blob([`${content}\n`], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${runId}_${step.stage}_i${step.iteration}_a${step.attempt}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const showStatus = finalStatus ?? stepStatus;

  return (
    <div className="log-card">
      <div className="log-toolbar">
        <div className="log-toolbar-group">
          <span className="toolbar-label">节点日志</span>
          <select
            value={selectedStepId ?? ""}
            onChange={(event) => onSelectStepId(event.target.value)}
          >
            {steps.length === 0 && <option value="">暂无节点记录</option>}
            {steps.map((item) => (
              <option key={item.id} value={item.id}>
                第 {item.iteration} 轮 · {stageLabel(item.stage)} · 尝试 #{item.attempt} ·{" "}
                {stepStatusLabel(item.status)}
              </option>
            ))}
          </select>
          <span className={`conn-badge conn-${connection}`}>
            <span className="conn-dot" />
            {CONNECTION_LABELS[connection]}
          </span>
          {showStatus && (
            <span className={`mini-status status-${showStatus}`}>
              {stepStatusLabel(showStatus)}
            </span>
          )}
        </div>
        <div className="log-toolbar-group">
          <select
            value={streamFilter}
            onChange={(event) => {
              setStreamFilter(event.target.value as "all" | StreamType);
              setCurrentMatch(0);
            }}
            aria-label="日志流过滤"
          >
            <option value="all">全部流</option>
            <option value="stdout">stdout</option>
            <option value="stderr">stderr</option>
            <option value="system">system</option>
          </select>
          <select
            value={levelFilter}
            onChange={(event) => {
              setLevelFilter(
                event.target.value as "all" | "info" | "warning" | "error",
              );
              setCurrentMatch(0);
            }}
            aria-label="日志级别过滤"
          >
            <option value="all">全部级别</option>
            <option value="info">info</option>
            <option value="warning">warning</option>
            <option value="error">error</option>
          </select>
          <input
            type="text"
            className="log-keyword-input"
            value={keywordInput}
            placeholder="关键字过滤 / 高亮"
            onChange={(event) => {
              setKeywordInput(event.target.value);
              setCurrentMatch(0);
            }}
          />
          {trimmedKeyword && (
            <div className="log-match-nav">
              <span className="log-match-count">
                第 {matches.length > 0 ? safeMatchIndex + 1 : 0} / {matches.length} 处
              </span>
              <button
                type="button"
                className="btn btn-ghost btn-xs btn-on-dark"
                onClick={() => jumpMatch(-1)}
                disabled={matches.length === 0}
              >
                上一处
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-xs btn-on-dark"
                onClick={() => jumpMatch(1)}
                disabled={matches.length === 0}
              >
                下一处
              </button>
            </div>
          )}
          <label className="checkbox-inline">
            <input
              type="checkbox"
              checked={autoScroll}
              onChange={(event) => setAutoScroll(event.target.checked)}
            />
            自动滚动
          </label>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-on-dark"
            onClick={() => setReloadKey((value) => value + 1)}
            disabled={!step}
          >
            <IconRefresh size={13} /> 刷新
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-on-dark"
            onClick={handleDownload}
            disabled={!step || lines.length === 0}
          >
            <IconDownload size={13} /> 下载原始日志
          </button>
        </div>
      </div>

      {error && (
        <div className="alert alert-error log-error">
          <IconAlert size={15} /> {error}
        </div>
      )}

      <div className="terminal-body" ref={bodyRef}>
        {!step && (
          <div className="terminal-placeholder">
            请选择一个节点记录以查看历史或实时日志
          </div>
        )}
        {step && loading && (
          <div className="terminal-placeholder">
            <IconSpinner size={16} /> 正在加载日志…
          </div>
        )}
        {step && !loading && !error && filteredLines.length === 0 && (
          <div className="terminal-placeholder">
            {lines.length === 0
              ? stepStatus === "RUNNING" || stepStatus === "PENDING"
                ? "等待 Agent 输出日志…"
                : "该节点暂无日志输出"
              : "没有符合过滤条件的日志行"}
          </div>
        )}
        {filteredLines.map((line) => (
          <div
            key={line.seq}
            ref={(element) => {
              if (element) lineRefs.current.set(line.seq, element);
              else lineRefs.current.delete(line.seq);
            }}
            className={`log-line stream-${line.stream} level-${line.level} ${
              focusedSeq === line.seq ? "is-focused-match" : ""
            }`}
          >
            <span className="log-seq">{line.seq}</span>
            <span className="log-ts">{formatClock(line.ts)}</span>
            <span className={`log-stream-tag stream-${line.stream}`}>
              {line.stream}
            </span>
            <span className="log-text">
              {renderHighlighted(line.text, keywordInput)}
            </span>
          </div>
        ))}
      </div>

      <div className="log-footer">
        <span>
          显示 {filteredLines.length} / 共 {lines.length} 行
          {step ? ` · ${step.id}` : ""}
        </span>
        <span className="mono">
          {step?.agent_profile_id ? `agent=${step.agent_profile_id}` : "system"}
        </span>
      </div>
    </div>
  );
}

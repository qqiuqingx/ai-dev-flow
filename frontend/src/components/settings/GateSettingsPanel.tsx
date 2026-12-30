import { useCallback, useEffect, useState } from "react";
import {
  describeError,
  getSettings,
  listProfiles,
  updateSettings,
} from "../../api/client";
import type { AgentProfile, AgentStage, Settings, SmtpSettings } from "../../api/types";
import {
  AGENT_STAGES,
  AGENT_STAGE_LABELS,
  EXECUTION_MODES,
  EXECUTION_MODE_HINTS,
  EXECUTION_MODE_LABELS,
  SEVERITY_LABELS,
  SEVERITY_ORDER,
} from "../../utils/format";
import {
  IconAlert,
  IconCheck,
  IconRefresh,
  IconSettings,
  IconShield,
  IconSpinner,
} from "../Icons";

function splitLines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

export function GateSettingsPanel() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [profiles, setProfiles] = useState<AgentProfile[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [smtpToText, setSmtpToText] = useState("");
  const [noProxyText, setNoProxyText] = useState("");
  const [globalGuidelines, setGlobalGuidelines] = useState("");
  const [globalChecklistText, setGlobalChecklistText] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [currentSettings, profileList] = await Promise.all([
        getSettings(),
        listProfiles(),
      ]);
      setSettings(currentSettings);
      setProfiles(profileList);
      setSmtpToText((currentSettings.notifications?.smtp?.to ?? []).join("\n"));
      setNoProxyText((currentSettings.jira?.no_proxy_hosts ?? []).join("\n"));
      setGlobalGuidelines(currentSettings.prompt_templates?.global_guidelines ?? "");
      setGlobalChecklistText(
        (currentSettings.prompt_templates?.global_review_checklist ?? []).join("\n"),
      );
      setError(null);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const updateAgent = (stage: AgentStage, value: string) => {
    setSettings((prev) =>
      prev
        ? {
            ...prev,
            default_stage_agents: { ...prev.default_stage_agents, [stage]: value },
          }
        : prev,
    );
  };

  const updateGate = <K extends keyof Settings["gate"]>(
    key: K,
    value: Settings["gate"][K],
  ) => {
    setSettings((prev) => (prev ? { ...prev, gate: { ...prev.gate, [key]: value } } : prev));
  };

  const updateSmtp = <K extends keyof SmtpSettings>(key: K, value: SmtpSettings[K]) => {
    setSettings((prev) =>
      prev
        ? {
            ...prev,
            notifications: {
              ...prev.notifications,
              smtp: { ...prev.notifications.smtp, [key]: value },
            },
          }
        : prev,
    );
  };

  const updateJira = <K extends keyof Settings["jira"]>(
    key: K,
    value: Settings["jira"][K],
  ) => {
    setSettings((prev) => (prev ? { ...prev, jira: { ...prev.jira, [key]: value } } : prev));
  };

  const updateDefaultExecutionMode = (mode: Settings["workflow"]["default_execution_mode"]) => {
    setSettings((prev) =>
      prev
        ? { ...prev, workflow: { ...prev.workflow, default_execution_mode: mode } }
        : prev,
    );
  };

  const handleSave = async () => {
    if (!settings) return;
    setNotice(null);
    setError(null);
    if (
      settings.gate.risk_score_threshold < 0 ||
      settings.gate.risk_score_threshold > 100
    ) {
      setError("风险分阈值必须在 0~100 之间");
      return;
    }
    if (
      settings.gate.max_changed_files < 0 ||
      settings.gate.max_changed_lines < 0 ||
      settings.gate.max_questions < 0
    ) {
      setError("门禁数量阈值不能为负数");
      return;
    }
    const smtpPayload: SmtpSettings = {
      ...settings.notifications.smtp,
      port: Number(settings.notifications.smtp.port) || 465,
      to: splitLines(smtpToText),
    };
    if (smtpPayload.password === "***") {
      delete smtpPayload.password;
    }
    const payload = {
      workflow: settings.workflow ?? { default_execution_mode: "step_by_step" },
      prompt_templates: {
        global_guidelines: globalGuidelines,
        global_review_checklist: splitLines(globalChecklistText),
      },
      default_stage_agents: settings.default_stage_agents,
      gate: settings.gate,
      notifications: {
        macos_desktop: settings.notifications.macos_desktop,
        smtp: smtpPayload,
        webhook: settings.notifications.webhook,
      },
      jira: {
        ...settings.jira,
        me: (settings.jira.me ?? "").trim(),
        no_proxy_hosts: splitLines(noProxyText),
      },
    };
    setSaving(true);
    try {
      const saved = await updateSettings(payload);
      setSettings(saved);
      setSmtpToText((saved.notifications?.smtp?.to ?? []).join("\n"));
      setNoProxyText((saved.jira?.no_proxy_hosts ?? []).join("\n"));
      setGlobalGuidelines(saved.prompt_templates?.global_guidelines ?? "");
      setGlobalChecklistText(
        (saved.prompt_templates?.global_review_checklist ?? []).join("\n"),
      );
      setNotice("全局执行模式、Prompt 规范、门禁、通知与 Jira 配置已保存");
    } catch (err) {
      setError(describeError(err));
    } finally {
      setSaving(false);
    }
  };

  if (loading && !settings) {
    return (
      <div className="card">
        <div className="card-body inline-loading">
          <IconSpinner size={16} /> 正在加载全局设置…
        </div>
      </div>
    );
  }

  return (
    <div className="settings-panel">
      <div className="panel-toolbar">
        <div className="muted small">
          全局默认执行模式、门禁阈值、默认阶段 Agent、通知渠道与 Jira 只读拉取配置
        </div>
        <div className="panel-toolbar-actions">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void load()}
            disabled={loading || saving}
          >
            {loading ? <IconSpinner size={13} /> : <IconRefresh size={13} />} 重新加载
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => void handleSave()}
            disabled={saving || !settings}
          >
            {saving ? <IconSpinner size={13} /> : <IconCheck size={13} />} 保存配置
          </button>
        </div>
      </div>

      {error && (
        <div className="alert alert-error">
          <IconAlert size={15} /> {error}
        </div>
      )}
      {notice && (
        <div className="alert alert-success">
          <IconCheck size={15} /> {notice}
        </div>
      )}

      {settings && (
        <div className="settings-sections">
          <section className="card">
            <div className="card-header">
              <h3>
                <IconSettings size={16} /> 默认阶段 Agent
              </h3>
              <span className="muted small">新建任务未显式指定时使用</span>
            </div>
            <div className="card-body">
              <div className="stage-agent-grid">
                {AGENT_STAGES.map((stage) => {
                  const candidates = profiles.filter(
                    (profile) =>
                      profile.enabled && profile.supported_stages.includes(stage),
                  );
                  const current = settings.default_stage_agents?.[stage] ?? "";
                  const currentAvailable = candidates.some((item) => item.id === current);
                  return (
                    <div className="field" key={stage}>
                      <label>{AGENT_STAGE_LABELS[stage]}</label>
                      <select
                        value={current}
                        onChange={(event) => updateAgent(stage, event.target.value)}
                      >
                        {!currentAvailable && (
                          <option value={current}>{current || "未配置"}（不可用）</option>
                        )}
                        {candidates.map((profile) => (
                          <option key={profile.id} value={profile.id}>
                            {profile.name} ({profile.id})
                          </option>
                        ))}
                      </select>
                    </div>
                  );
                })}
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h3>
                <IconSettings size={16} /> 默认执行模式
              </h3>
              <span className="muted small">新建任务未显式指定时使用</span>
            </div>
            <div className="card-body">
              <div className="field">
                <label>默认执行模式（workflow.default_execution_mode）</label>
                <select
                  value={settings.workflow?.default_execution_mode ?? "step_by_step"}
                  onChange={(event) =>
                    updateDefaultExecutionMode(
                      event.target.value as Settings["workflow"]["default_execution_mode"],
                    )
                  }
                >
                  {EXECUTION_MODES.map((mode) => (
                    <option key={mode} value={mode}>
                      {EXECUTION_MODE_LABELS[mode]}（{mode}）
                    </option>
                  ))}
                </select>
                <p className="hint">
                  {
                    EXECUTION_MODE_HINTS[
                      settings.workflow?.default_execution_mode ?? "step_by_step"
                    ]
                  }
                </p>
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h3>
                <IconSettings size={16} /> 全局研发规范与审查 Checklist
              </h3>
              <span className="muted small">prompt_templates · 对所有仓库生效并叠加仓库级配置</span>
            </div>
            <div className="card-body">
              <div className="field">
                <label>全局研发规范（global_guidelines）</label>
                <textarea
                  rows={4}
                  value={globalGuidelines}
                  placeholder="如：所有接口变更必须保持向后兼容；涉及数据源路由需显式声明；异步任务需传递 MDC 上下文"
                  onChange={(event) => setGlobalGuidelines(event.target.value)}
                />
                <p className="hint">
                  注入拆解、实现与审查 Prompt；与仓库级 repo_guidelines 合并使用。
                </p>
              </div>
              <div className="field">
                <label>全局审查 Checklist（每行一条）</label>
                <textarea
                  rows={4}
                  className="mono"
                  value={globalChecklistText}
                  placeholder={"多库数据源路由核对\nDDL 变更核对\n异步任务 ThreadLocal/MDC 日志上下文核对"}
                  onChange={(event) => setGlobalChecklistText(event.target.value)}
                />
                <p className="hint">
                  审查 Agent 需逐项核对并在 review.checklist_results 中输出 pass/warn/fail/na。
                </p>
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h3>
                <IconShield size={16} /> 门禁规则
              </h3>
              <span className="muted small">硬门禁命中或软指标超阈值将强制转人工介入</span>
            </div>
            <div className="card-body">
              <div className="form-grid-4">
                <div className="field">
                  <label>综合风险分阈值（0~100）</label>
                  <input
                    type="number"
                    min={0}
                    max={100}
                    value={settings.gate.risk_score_threshold}
                    onChange={(event) =>
                      updateGate("risk_score_threshold", Number(event.target.value) || 0)
                    }
                  />
                </div>
                <div className="field">
                  <label>最大变更文件数</label>
                  <input
                    type="number"
                    min={0}
                    value={settings.gate.max_changed_files}
                    onChange={(event) =>
                      updateGate("max_changed_files", Number(event.target.value) || 0)
                    }
                  />
                </div>
                <div className="field">
                  <label>最大变更行数</label>
                  <input
                    type="number"
                    min={0}
                    value={settings.gate.max_changed_lines}
                    onChange={(event) =>
                      updateGate("max_changed_lines", Number(event.target.value) || 0)
                    }
                  />
                </div>
                <div className="field">
                  <label>最大疑问点数</label>
                  <input
                    type="number"
                    min={0}
                    value={settings.gate.max_questions}
                    onChange={(event) =>
                      updateGate("max_questions", Number(event.target.value) || 0)
                    }
                  />
                </div>
              </div>

              <div className="field">
                <label>阻塞级疑问严重度</label>
                <div className="checkbox-group">
                  {SEVERITY_ORDER.map((severity) => {
                    const checked = settings.gate.block_severities.includes(severity);
                    return (
                      <label className="checkbox-inline" key={severity}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(event) => {
                            const nextSet = new Set(settings.gate.block_severities);
                            if (event.target.checked) nextSet.add(severity);
                            else nextSet.delete(severity);
                            updateGate(
                              "block_severities",
                              SEVERITY_ORDER.filter((item) => nextSet.has(item)),
                            );
                          }}
                        />
                        {SEVERITY_LABELS[severity]}（{severity}）
                      </label>
                    );
                  })}
                </div>
              </div>

              <label className="toggle-row compact">
                <input
                  type="checkbox"
                  checked={settings.gate.default_auto_merge}
                  onChange={(event) =>
                    updateGate("default_auto_merge", event.target.checked)
                  }
                />
                <span className="toggle-track" />
                <span>
                  <strong>默认自动本地合并</strong>
                  <em>安全默认关闭；开启后新建任务未显式指定 auto_merge 时将继承该值</em>
                </span>
              </label>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h3>通知配置</h3>
              <span className="muted small">通知均为 best-effort，不影响主流程</span>
            </div>
            <div className="card-body">
              <div className="notif-grid">
                <div className="notif-card">
                  <div className="notif-head">
                    <strong>macOS 桌面通知</strong>
                    <label className="switch-inline">
                      <input
                        type="checkbox"
                        checked={settings.notifications.macos_desktop.enabled}
                        onChange={(event) =>
                          setSettings((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  notifications: {
                                    ...prev.notifications,
                                    macos_desktop: { enabled: event.target.checked },
                                  },
                                }
                              : prev,
                          )
                        }
                      />
                      <span className="toggle-track" />
                    </label>
                  </div>
                  <p className="muted small">
                    通过 osascript display notification 发送本地桌面提醒；非 macOS 自动跳过。
                  </p>
                </div>

                <div className="notif-card">
                  <div className="notif-head">
                    <strong>Webhook 通知</strong>
                    <label className="switch-inline">
                      <input
                        type="checkbox"
                        checked={settings.notifications.webhook.enabled}
                        onChange={(event) =>
                          setSettings((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  notifications: {
                                    ...prev.notifications,
                                    webhook: {
                                      ...prev.notifications.webhook,
                                      enabled: event.target.checked,
                                    },
                                  },
                                }
                              : prev,
                          )
                        }
                      />
                      <span className="toggle-track" />
                    </label>
                  </div>
                  <div className="field">
                    <label>Webhook URL</label>
                    <input
                      type="text"
                      className="mono"
                      value={settings.notifications.webhook.url}
                      placeholder="https://example.com/webhook"
                      onChange={(event) =>
                        setSettings((prev) =>
                          prev
                            ? {
                                ...prev,
                                notifications: {
                                  ...prev.notifications,
                                  webhook: {
                                    ...prev.notifications.webhook,
                                    url: event.target.value,
                                  },
                                },
                              }
                            : prev,
                        )
                      }
                    />
                  </div>
                </div>
              </div>

              <div className="notif-card smtp-card">
                <div className="notif-head">
                  <strong>SMTP 邮件通知</strong>
                  <label className="switch-inline">
                    <input
                      type="checkbox"
                      checked={settings.notifications.smtp.enabled}
                      onChange={(event) => updateSmtp("enabled", event.target.checked)}
                    />
                    <span className="toggle-track" />
                  </label>
                </div>
                <div className="form-grid-4">
                  <div className="field">
                    <label>SMTP Host</label>
                    <input
                      type="text"
                      value={settings.notifications.smtp.host}
                      placeholder="smtp.example.com"
                      onChange={(event) => updateSmtp("host", event.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>端口</label>
                    <input
                      type="number"
                      min={1}
                      max={65535}
                      value={settings.notifications.smtp.port}
                      onChange={(event) =>
                        updateSmtp("port", Number(event.target.value) || 465)
                      }
                    />
                  </div>
                  <div className="field">
                    <label>用户名</label>
                    <input
                      type="text"
                      value={settings.notifications.smtp.username}
                      placeholder="发件账号"
                      onChange={(event) => updateSmtp("username", event.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>密码环境变量名</label>
                    <input
                      type="text"
                      className="mono"
                      value={settings.notifications.smtp.password_env}
                      placeholder="SMTP_PASSWORD"
                      onChange={(event) => updateSmtp("password_env", event.target.value)}
                    />
                  </div>
                </div>
                <div className="field">
                  <label>收件人（每行一个邮箱）</label>
                  <textarea
                    rows={2}
                    value={smtpToText}
                    placeholder="dev@example.com"
                    onChange={(event) => setSmtpToText(event.target.value)}
                  />
                </div>
              </div>
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <h3>Jira 只读配置</h3>
              <span className="muted small">严格仅执行 GET 请求，凭证不落日志</span>
            </div>
            <div className="card-body">
              <div className="form-grid-2">
                <div className="field">
                  <label>Jira Base URL</label>
                  <input
                    type="text"
                    className="mono"
                    value={settings.jira.base_url}
                    placeholder="http://jira.example.com"
                    onChange={(event) => updateJira("base_url", event.target.value)}
                  />
                </div>
                <div className="field">
                  <label>凭证来源</label>
                  <select
                    value={settings.jira.credential_source}
                    onChange={(event) =>
                      updateJira(
                        "credential_source",
                        event.target.value as "rbw" | "env",
                      )
                    }
                  >
                    <option value="rbw">rbw（Bitwarden CLI，失败回退环境变量）</option>
                    <option value="env">环境变量（JIRA_USERNAME / JIRA_PASSWORD）</option>
                  </select>
                </div>
                <div className="field">
                  <label>rbw Entry</label>
                  <input
                    type="text"
                    className="mono"
                    value={settings.jira.rbw_entry}
                    placeholder="jira-login"
                    onChange={(event) => updateJira("rbw_entry", event.target.value)}
                  />
                </div>
                <div className="field">
                  <label>Jira 用户名（可选）</label>
                  <input
                    type="text"
                    className="mono"
                    value={settings.jira.me ?? ""}
                    placeholder="留空自动通过 /rest/api/2/myself 解析当前用户"
                    onChange={(event) => updateJira("me", event.target.value)}
                  />
                  <p className="hint">
                    用于「我的 Jira 任务 / 归属我的故事」的 assignee 与开发负责人过滤；留空时自动解析。
                  </p>
                </div>
                <div className="field">
                  <label>代理绕过主机（每行一个 no_proxy 主机）</label>
                  <textarea
                    rows={3}
                    className="mono"
                    value={noProxyText}
                    placeholder="jira.example.com"
                    onChange={(event) => setNoProxyText(event.target.value)}
                  />
                </div>
              </div>
            </div>
          </section>

          <div className="settings-save-row">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void handleSave()}
              disabled={saving}
            >
              {saving ? <IconSpinner size={14} /> : <IconCheck size={14} />} 保存全部配置
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

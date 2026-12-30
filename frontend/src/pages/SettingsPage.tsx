import { useState } from "react";
import { AgentProfilesPanel } from "../components/settings/AgentProfilesPanel";
import { GateSettingsPanel } from "../components/settings/GateSettingsPanel";
import { ReposPanel } from "../components/settings/ReposPanel";
import { IconFile, IconShield, IconTerminal } from "../components/Icons";

type SettingsTab = "agents" | "repos" | "gate";

export function SettingsPage() {
  const [activeTab, setActiveTab] = useState<SettingsTab>("agents");

  return (
    <div className="page-settings">
      <div className="page-heading">
        <div>
          <h1>系统配置</h1>
          <p className="muted">
            管理 Agent Profile、目标仓库与全局执行模式 / 门禁 / 通知 / Jira 配置
          </p>
        </div>
      </div>

      <div className="tabs-wrapper">
        <div className="tabs-bar" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "agents"}
            className={`tab ${activeTab === "agents" ? "active" : ""}`}
            onClick={() => setActiveTab("agents")}
          >
            <IconTerminal size={15} /> Agent 配置
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "repos"}
            className={`tab ${activeTab === "repos" ? "active" : ""}`}
            onClick={() => setActiveTab("repos")}
          >
            <IconFile size={15} /> 仓库配置
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "gate"}
            className={`tab ${activeTab === "gate" ? "active" : ""}`}
            onClick={() => setActiveTab("gate")}
          >
            <IconShield size={15} /> 门禁与通知
          </button>
        </div>
        <div className="tab-panel">
          {activeTab === "agents" && <AgentProfilesPanel />}
          {activeTab === "repos" && <ReposPanel />}
          {activeTab === "gate" && <GateSettingsPanel />}
        </div>
      </div>
    </div>
  );
}

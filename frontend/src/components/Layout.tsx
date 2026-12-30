import { useState } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import { NewRunDrawer } from "./NewRunDrawer";
import { IconChart, IconList, IconPlus, IconSettings, IconTerminal } from "./Icons";

export function Layout() {
  const location = useLocation();
  const navigate = useNavigate();
  const [drawerOpen, setDrawerOpen] = useState(false);

  const path = location.pathname;
  const runsActive = path === "/" || path.startsWith("/runs");
  const analyticsActive = path.startsWith("/analytics");
  const settingsActive = path.startsWith("/settings");

  return (
    <div className="app-shell">
      <header className="navbar">
        <div className="container navbar-inner">
          <Link to="/" className="brand">
            <span className="brand-mark">
              <IconTerminal size={18} />
            </span>
            <span className="brand-text">
              <strong>ai-dev-flow</strong>
              <span>AI 研发流程编排</span>
            </span>
          </Link>
          <nav className="nav-links">
            <Link to="/" className={`nav-link ${runsActive ? "active" : ""}`}>
              <IconList size={15} /> 任务列表
            </Link>
            <Link
              to="/analytics"
              className={`nav-link ${analyticsActive ? "active" : ""}`}
            >
              <IconChart size={15} /> 质量统计
            </Link>
            <Link to="/settings" className={`nav-link ${settingsActive ? "active" : ""}`}>
              <IconSettings size={15} /> 系统配置
            </Link>
          </nav>
          <button
            type="button"
            className="btn btn-primary navbar-cta"
            onClick={() => setDrawerOpen(true)}
          >
            <IconPlus size={15} /> 新建任务
          </button>
        </div>
      </header>
      <main className="page">
        <div className="container">
          <Outlet />
        </div>
      </main>
      <NewRunDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        onCreated={(run) => {
          setDrawerOpen(false);
          navigate(`/runs/${encodeURIComponent(run.id)}`);
        }}
      />
    </div>
  );
}

import { useState, type ReactNode } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import {
  Activity,
  BarChart3,
  Bot,
  Cpu,
  Database,
  ExternalLink,
  FileCode2,
  FlaskConical,
  GitBranch,
  Info,
  LayoutDashboard,
  LogOut,
  Menu,
  Settings as SettingsIcon,
  Shield,
  Sparkles,
  Users,
  Wallet,
  X,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";

const NAV_GROUPS = [
  {
    label: "Platform",
    items: [
      { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
      { to: "/tracing", label: "Request Traces", icon: Activity },
      { to: "/usage", label: "Usage & Analytics", icon: BarChart3 },
      { to: "/budgets", label: "Budgets", icon: Wallet },
    ],
  },
  {
    label: "Gateway & Policies",
    items: [
      { to: "/teams", label: "Teams & Keys", icon: Users },
      { to: "/providers", label: "Providers & Models", icon: Cpu },
      { to: "/cache", label: "Semantic Cache", icon: Database },
      { to: "/guardrails", label: "Guardrails", icon: Shield },
    ],
  },
  {
    label: "AI Engineering",
    items: [
      { to: "/prompts", label: "Prompt Registry", icon: FileCode2 },
      { to: "/evaluations", label: "Evaluations", icon: FlaskConical },
      { to: "/experiments", label: "A/B & Shadow", icon: GitBranch },
      { to: "/refund-agent", label: "Refund Agent", icon: Bot },
      { to: "/sample-app", label: "Sample Client App", icon: Sparkles },
      { to: "/settings", label: "Settings", icon: SettingsIcon },
      { to: "/about", label: "About", icon: Info },
    ],
  },
];

export function Layout({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);

  const handleLogout = async () => {
    await logout();
    navigate("/login");
  };

  return (
    <div className="shell">
      <aside className={`sidebar ${open ? "open" : ""}`}>
        <div className="sidebar-brand">
          <div className="brand-mark">T</div>
          <div>
            <div className="brand-title">Tomato AI</div>
            <div className="brand-sub">LLM Control Plane</div>
          </div>
        </div>
        <nav className="sidebar-nav" aria-label="Main navigation">
          {NAV_GROUPS.map((group) => (
            <div key={group.label}>
              <div className="nav-section">{group.label}</div>
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
                    onClick={() => setOpen(false)}
                  >
                    <Icon size={16} />
                    <span>{item.label}</span>
                  </NavLink>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: 12, fontWeight: 600, color: "#fff", overflow: "hidden", textOverflow: "ellipsis" }}>
              {user?.name}
            </div>
            <div style={{ fontSize: 11, color: "#94a3b8" }}>
              {user?.role === "admin" ? "Platform Admin" : "Team User"}
            </div>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            style={{ color: "#cbd5e1" }}
            onClick={handleLogout}
            title="Sign out"
            aria-label="Sign out"
          >
            <LogOut size={15} />
          </button>
        </div>
      </aside>

      <div className="main-col">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="mobile-menu-btn"
              onClick={() => setOpen((v) => !v)}
              aria-label="Toggle navigation"
            >
              {open ? <X size={18} /> : <Menu size={18} />}
            </button>
            <span style={{ fontWeight: 600, fontSize: 13, color: "var(--text-secondary)" }}>
              Enterprise AI Infrastructure Gateway
            </span>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <a
              href="/sample-app"
              target="_blank"
              rel="noopener noreferrer"
              className="btn btn-secondary btn-sm"
              style={{ textDecoration: "none" }}
            >
              <ExternalLink size={13} /> Sample Client Site
            </a>
            <span className="badge badge-success">Gateway Online</span>
            <span className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
              {user?.email}
            </span>
          </div>
        </header>
        <main className="page">{children}</main>
      </div>
    </div>
  );
}

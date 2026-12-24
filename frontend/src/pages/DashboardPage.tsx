import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, RefreshCw } from "lucide-react";
import { apiRequest } from "../api/client";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
  formatInr,
  formatTime,
} from "../components/UiPrimitives";

interface OverviewData {
  total_requests: number;
  succeeded_requests: number;
  failed_requests: number;
  success_rate: number;
  error_rate: number;
  cache_hits: number;
  cache_hit_ratio: number;
  fallback_count: number;
  guardrail_events: number;
  latency_p50_ms: number;
  latency_p95_ms: number;
  total_tokens: number;
  total_cost_inr: string;
  configured_budget_inr: string;
  provider_distribution: { provider: string; attempts: number; tokens: number; cost_inr: string }[];
  team_breakdown: {
    team_id: string;
    team_name: string;
    budget_inr: string | null;
    spend_inr: string;
    tokens: number;
  }[];
  recent_activity: {
    id: string;
    client_request_id: string;
    team_name: string;
    status: string;
    provider: string | null;
    model: string | null;
    latency_ms: number | null;
    cache_hit: boolean;
    fallback_used: boolean;
    total_tokens: number | null;
    cost_inr: string | null;
    created_at: string;
  }[];
}

export function DashboardPage() {
  const [data, setData] = useState<OverviewData | null>(null);
  const [days, setDays] = useState(30);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiRequest<OverviewData>(`/admin/v1/overview?days=${days}`);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [days]);

  return (
    <>
      <PageHeader
        title="Platform Overview"
        subtitle="Real-time gateway traffic, latency percentiles, provider mix, cache efficiency, and INR spend."
        actions={
          <>
            <select
              className="select"
              style={{ width: "auto" }}
              value={days}
              onChange={(e) => setDays(Number(e.target.value))}
              aria-label="Time window"
            >
              <option value={7}>Last 7 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </select>
            <button type="button" className="btn btn-secondary" onClick={() => void load()}>
              <RefreshCw size={14} /> Refresh
            </button>
          </>
        }
      />

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      <div className="card">
        <div className="card-title">
          <span>New User Quick Demo Walkthrough (5 Steps)</span>
          <Link to="/about" className="btn btn-ghost btn-sm" style={{ textDecoration: "none" }}>
            Full Guide <ArrowRight size={13} />
          </Link>
        </div>
        <div className="grid-kpi" style={{ gap: 10 }}>
          {[
            { n: "1", title: "Providers", desc: "Verify Groq & Gemini active", to: "/providers" },
            { n: "2", title: "Create Team Key", desc: "Set ₹ budget & copy tap_ key", to: "/teams" },
            { n: "3", title: "Sample App", desc: "Test live chat, cache & PII", to: "/sample-app" },
            { n: "4", title: "Refund Agent", desc: "Run tool calls via gateway", to: "/refund-agent" },
            { n: "5", title: "Traces & MCP", desc: "Inspect spend, latency & A/B", to: "/tracing" },
          ].map((step) => (
            <Link
              key={step.n}
              to={step.to}
              style={{
                padding: 12,
                borderRadius: 8,
                border: "1px solid var(--border)",
                background: "var(--surface-muted)",
                textDecoration: "none",
                color: "inherit",
                display: "flex",
                flexDirection: "column",
                gap: 4,
              }}
            >
              <div style={{ fontWeight: 600, fontSize: 13 }}>
                Step {step.n}: {step.title}
              </div>
              <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>{step.desc}</div>
            </Link>
          ))}
        </div>
      </div>

      {loading && !data ? (
        <LoadingCard label="Loading gateway telemetry..." />
      ) : data ? (
        <>
          <div className="grid-kpi">
            <div className="card">
              <div className="kpi-label">Total Requests</div>
              <div className="kpi-value">{data.total_requests.toLocaleString()}</div>
              <div className="kpi-meta">
                Success {(data.success_rate * 100).toFixed(1)}% · Error{" "}
                {(data.error_rate * 100).toFixed(1)}%
              </div>
            </div>
            <div className="card">
              <div className="kpi-label">Total Tokens</div>
              <div className="kpi-value">{data.total_tokens.toLocaleString()}</div>
              <div className="kpi-meta">Fallbacks triggered: {data.fallback_count}</div>
            </div>
            <div className="card">
              <div className="kpi-label">Estimated Expenditure</div>
              <div className="kpi-value">{formatInr(data.total_cost_inr)}</div>
              <div className="kpi-meta">
                Budget allocated: {formatInr(data.configured_budget_inr)}
              </div>
            </div>
            <div className="card">
              <div className="kpi-label">Gateway Latency</div>
              <div className="kpi-value">{data.latency_p50_ms} ms</div>
              <div className="kpi-meta">p95 latency: {data.latency_p95_ms} ms</div>
            </div>
            <div className="card">
              <div className="kpi-label">Cache Hit Ratio</div>
              <div className="kpi-value">{(data.cache_hit_ratio * 100).toFixed(1)}%</div>
              <div className="kpi-meta">
                {data.cache_hits} hits · {data.guardrail_events} guardrail events
              </div>
            </div>
          </div>

          <div className="grid-2">
            <div className="card">
              <h2 className="card-title">Provider Distribution</h2>
              {data.provider_distribution.length === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
                  No provider attempts recorded in this window.
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {data.provider_distribution.map((p) => {
                    const totalAttempts = data.provider_distribution.reduce(
                      (acc, x) => acc + x.attempts,
                      0,
                    );
                    const pct = totalAttempts ? Math.round((p.attempts / totalAttempts) * 100) : 0;
                    return (
                      <div key={p.provider}>
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            fontSize: 13,
                            marginBottom: 4,
                          }}
                        >
                          <span style={{ fontWeight: 600 }}>{p.provider}</span>
                          <span className="mono" style={{ color: "var(--text-secondary)" }}>
                            {p.attempts} attempts ({pct}%) · {formatInr(p.cost_inr)}
                          </span>
                        </div>
                        <div className="bar-track">
                          <div className="bar-fill" style={{ width: `${pct}%` }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="card">
              <h2 className="card-title">Team Budget Consumption</h2>
              {data.team_breakdown.length === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
                  No teams configured yet.
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {data.team_breakdown.slice(0, 6).map((t) => {
                    const budget = t.budget_inr ? Number(t.budget_inr) : 0;
                    const spend = Number(t.spend_inr);
                    const pct = budget > 0 ? Math.min(100, Math.round((spend / budget) * 100)) : 0;
                    return (
                      <div key={t.team_id}>
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            fontSize: 13,
                            marginBottom: 4,
                          }}
                        >
                          <span style={{ fontWeight: 600 }}>{t.team_name}</span>
                          <span className="mono" style={{ color: "var(--text-secondary)" }}>
                            {formatInr(t.spend_inr)} /{" "}
                            {t.budget_inr ? formatInr(t.budget_inr) : "Unlimited"}
                          </span>
                        </div>
                        <div className="bar-track">
                          <div
                            className="bar-fill"
                            style={{
                              width: `${pct}%`,
                              background: pct >= 85 ? "var(--warning)" : "var(--accent)",
                            }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          <div className="card">
            <h2 className="card-title">Recent Gateway Activity</h2>
            {data.recent_activity.length === 0 ? (
              <EmptyState
                title="No traffic yet"
                detail="Send a request to /v1/chat/completions or run the Refund Agent to see live traces."
              />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Request ID</th>
                      <th>Team</th>
                      <th>Provider / Model</th>
                      <th>Status</th>
                      <th>Flags</th>
                      <th>Latency</th>
                      <th>Tokens</th>
                      <th>Cost</th>
                      <th>Timestamp</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.recent_activity.map((item) => (
                      <tr key={item.id}>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {item.client_request_id}
                        </td>
                        <td>{item.team_name}</td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {item.provider || "—"} / {item.model || "—"}
                        </td>
                        <td>
                          <StatusBadge status={item.status} />
                        </td>
                        <td>
                          {item.cache_hit && <span className="badge badge-info">cache</span>}{" "}
                          {item.fallback_used && (
                            <span className="badge badge-warning">fallback</span>
                          )}
                        </td>
                        <td className="mono">
                          {item.latency_ms !== null ? `${item.latency_ms} ms` : "—"}
                        </td>
                        <td className="mono">{item.total_tokens ?? "—"}</td>
                        <td className="mono">{formatInr(item.cost_inr)}</td>
                        <td style={{ color: "var(--text-muted)", fontSize: 12 }}>
                          {formatTime(item.created_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      ) : null}
    </>
  );
}

import { useEffect, useState, type FormEvent } from "react";
import { Award, GitBranch, Layers, Play, Square, Terminal } from "lucide-react";
import { apiRequest } from "../api/client";
import { useAuth } from "../context/AuthContext";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
  formatInr,
  formatTime,
} from "../components/UiPrimitives";

interface VariantStats {
  requests: number;
  succeeded: number;
  success_rate: number;
  error_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  avg_tokens: number;
  total_cost_inr: string;
}

interface ExperimentItem {
  id: string;
  name: string;
  team_id: string | null;
  is_active: boolean;
  variant_a_provider: string;
  variant_a_model: string;
  variant_b_provider: string;
  variant_b_model: string;
  traffic_b_pct: number;
  winner_variant: string | null;
  created_at: string;
  metrics: {
    variant_a: VariantStats;
    variant_b: VariantStats;
    recommended_winner: "A" | "B" | null;
  };
}

interface ShadowPolicy {
  id: string;
  team_id: string | null;
  is_enabled: boolean;
  sample_rate_pct: number;
  candidate_provider: string;
  candidate_model: string;
  updated_at: string;
}

interface ShadowComparison {
  team_id: string;
  request_id: string;
  primary_provider: string;
  primary_model: string;
  primary_latency_ms: number;
  primary_cost_inr: string;
  primary_preview: string;
  candidate_provider: string;
  candidate_model: string;
  candidate_latency_ms: number;
  candidate_cost_inr: string;
  candidate_status: string;
  candidate_preview: string;
  similarity_score: number;
  created_at: string;
}

interface ShadowReport {
  total_runs: number;
  candidate_success_rate: number;
  avg_primary_latency_ms: number;
  avg_candidate_latency_ms: number;
  avg_similarity_score: number;
  total_primary_cost_inr: string;
  total_candidate_cost_inr: string;
  comparisons: ShadowComparison[];
}

export function ExperimentsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [teams, setTeams] = useState<{ id: string; name: string }[]>([]);
  const [experiments, setExperiments] = useState<ExperimentItem[]>([]);
  const [shadowPolicies, setShadowPolicies] = useState<ShadowPolicy[]>([]);
  const [shadowReport, setShadowReport] = useState<ShadowReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Create A/B experiment form
  const [expName, setExpName] = useState("Groq vs Gemini Routing Test");
  const [expTeamId, setExpTeamId] = useState("");
  const [varAProv, setVarAProv] = useState("groq");
  const [varAModel, setVarAModel] = useState("openai/gpt-oss-20b");
  const [varBProv, setVarBProv] = useState("gemini");
  const [varBModel, setVarBModel] = useState("gemini-2.0-flash");
  const [trafficB, setTrafficB] = useState("50");

  // Shadow policy form
  const [shadowTeamId, setShadowTeamId] = useState("");
  const [shadowEnabled, setShadowEnabled] = useState(true);
  const [shadowRate, setShadowRate] = useState("100");
  const [shadowProv, setShadowProv] = useState("gemini");
  const [shadowModel, setShadowModel] = useState("gemini-2.0-flash");

  // MCP query runner
  const [mcpTool, setMcpTool] = useState("top_spending_team");
  const [mcpPeriod, setMcpPeriod] = useState("yesterday");
  const [mcpTimezone, setMcpTimezone] = useState("Asia/Kolkata");
  const [mcpOutput, setMcpOutput] = useState<string | null>(null);
  const [mcpRunning, setMcpRunning] = useState(false);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [t, exps, shPol, shRep] = await Promise.all([
        apiRequest<{ id: string; name: string }[]>("/admin/v1/teams"),
        apiRequest<ExperimentItem[]>("/admin/v1/experiments"),
        apiRequest<ShadowPolicy[]>("/admin/v1/shadow"),
        apiRequest<ShadowReport>("/admin/v1/shadow/report"),
      ]);
      setTeams(t);
      setExperiments(exps);
      setShadowPolicies(shPol);
      setShadowReport(shRep);
      if (t.length > 0 && !expTeamId) setExpTeamId(t[0].id);
      if (t.length > 0 && !shadowTeamId) setShadowTeamId(t[0].id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load routing experiments.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleCreateExp = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await apiRequest("/admin/v1/experiments", {
        method: "POST",
        body: JSON.stringify({
          name: expName.trim(),
          team_id: expTeamId || null,
          variant_a_provider: varAProv,
          variant_a_model: varAModel.trim(),
          variant_b_provider: varBProv,
          variant_b_model: varBModel.trim(),
          traffic_b_pct: Number(trafficB),
        }),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start A/B experiment.");
    }
  };

  const handleStopExp = async (id: string) => {
    setError(null);
    try {
      await apiRequest(`/admin/v1/experiments/${id}/stop`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not stop experiment.");
    }
  };

  const handlePromoteExp = async (id: string, winner: "A" | "B") => {
    setError(null);
    try {
      await apiRequest(`/admin/v1/experiments/${id}/promote`, {
        method: "POST",
        body: JSON.stringify({ winner }),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not promote winner.");
    }
  };

  const handleSaveShadow = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await apiRequest("/admin/v1/shadow", {
        method: "PUT",
        body: JSON.stringify({
          team_id: shadowTeamId || null,
          is_enabled: shadowEnabled,
          sample_rate_pct: Number(shadowRate),
          candidate_provider: shadowProv,
          candidate_model: shadowModel.trim(),
        }),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save shadow policy.");
    }
  };

  const handleRunMcp = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setMcpRunning(true);
    try {
      const resp = await apiRequest<{ result?: unknown; error?: { message: string } }>("/mcp", {
        method: "POST",
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "tools/call",
          params: {
            name: mcpTool,
            arguments: { period: mcpPeriod, timezone: mcpTimezone },
          },
        }),
      });
      setMcpOutput(JSON.stringify(resp.result ?? resp, null, 2));
    } catch (err) {
      setError(err instanceof Error ? err.message : "MCP query failed.");
    } finally {
      setMcpRunning(false);
    }
  };

  return (
    <>
      <PageHeader
        title="A/B Routing, Shadow Traffic & MCP"
        subtitle="Split live traffic across candidate models, mirror shadow completions asynchronously, and run live MCP platform analytics."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      <div className="grid-2" style={{ alignItems: "start" }}>
        <form className="card" onSubmit={handleCreateExp} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <h2 className="card-title">
            <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <GitBranch size={16} /> Start A/B Routing Experiment
            </span>
          </h2>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="ab-name">Experiment Name</label>
              <input id="ab-name" className="input" value={expName} onChange={(e) => setExpName(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="ab-team">Scope</label>
              <select id="ab-team" className="select" value={expTeamId} onChange={(e) => setExpTeamId(e.target.value)}>
                {isAdmin && <option value="">Global (all teams)</option>}
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="ab-a-prov">Variant A Provider</label>
              <input id="ab-a-prov" className="input mono" value={varAProv} onChange={(e) => setVarAProv(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="ab-a-mod">Variant A Model</label>
              <input id="ab-a-mod" className="input mono" value={varAModel} onChange={(e) => setVarAModel(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="ab-b-prov">Variant B Provider</label>
              <input id="ab-b-prov" className="input mono" value={varBProv} onChange={(e) => setVarBProv(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="ab-b-mod">Variant B Model</label>
              <input id="ab-b-mod" className="input mono" value={varBModel} onChange={(e) => setVarBModel(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="ab-pct">Traffic to Variant B (%)</label>
              <input id="ab-pct" type="number" min={0} max={100} className="input mono" value={trafficB} onChange={(e) => setTrafficB(e.target.value)} required />
            </div>
          </div>
          <button type="submit" className="btn btn-primary">
            <Play size={14} /> Launch Experiment (for model="auto")
          </button>
        </form>

        <form className="card" onSubmit={handleSaveShadow} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <h2 className="card-title">
            <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Layers size={16} /> Configure Async Shadow Traffic
            </span>
          </h2>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="sh-team">Team Scope</label>
              <select id="sh-team" className="select" value={shadowTeamId} onChange={(e) => setShadowTeamId(e.target.value)}>
                {isAdmin && <option value="">Global</option>}
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="sh-rate">Sample Rate (%)</label>
              <input id="sh-rate" type="number" min={0} max={100} className="input mono" value={shadowRate} onChange={(e) => setShadowRate(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="sh-prov">Candidate Provider</label>
              <input id="sh-prov" className="input mono" value={shadowProv} onChange={(e) => setShadowProv(e.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="sh-mod">Candidate Model</label>
              <input id="sh-mod" className="input mono" value={shadowModel} onChange={(e) => setShadowModel(e.target.value)} required />
            </div>
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, cursor: "pointer" }}>
            <input type="checkbox" checked={shadowEnabled} onChange={(e) => setShadowEnabled(e.target.checked)} />
            Enable non-blocking shadow mirroring
          </label>
          <button type="submit" className="btn btn-secondary">
            Save Shadow Policy
          </button>
          {shadowPolicies.length > 0 && (
            <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
              Active policies: {shadowPolicies.filter((p) => p.is_enabled).length} / {shadowPolicies.length}
            </div>
          )}
        </form>
      </div>

      {loading ? (
        <LoadingCard />
      ) : (
        <>
          <div className="card">
            <h2 className="card-title">Live A/B Experiments &amp; Online Metrics ({experiments.length})</h2>
            {experiments.length === 0 ? (
              <EmptyState title="No experiments yet" detail="Launch an A/B experiment above and send requests with model='auto'." />
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {experiments.map((exp) => (
                  <div key={exp.id} style={{ padding: 14, borderRadius: 8, border: "1px solid var(--border, #e2e8f0)" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <strong>{exp.name}</strong>
                        <StatusBadge status={exp.is_active ? "active" : "closed"} />
                        {exp.winner_variant && (
                          <span className="badge badge-success">Winner: {exp.winner_variant}</span>
                        )}
                        {exp.metrics.recommended_winner && !exp.winner_variant && (
                          <span className="badge badge-info">Recommended: {exp.metrics.recommended_winner}</span>
                        )}
                      </div>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {exp.is_active && (
                          <>
                            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void handlePromoteExp(exp.id, "A")}>
                              <Award size={13} /> Promote A
                            </button>
                            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void handlePromoteExp(exp.id, "B")}>
                              <Award size={13} /> Promote B
                            </button>
                            <button type="button" className="btn btn-danger btn-sm" onClick={() => void handleStopExp(exp.id)}>
                              <Square size={13} /> Stop
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>Variant</th>
                            <th>Target</th>
                            <th>Split</th>
                            <th>Requests</th>
                            <th>Success</th>
                            <th>p95 Latency</th>
                            <th>Cost (INR)</th>
                          </tr>
                        </thead>
                        <tbody>
                          <tr>
                            <td><strong>A</strong></td>
                            <td className="mono">{exp.variant_a_provider}/{exp.variant_a_model}</td>
                            <td>{100 - exp.traffic_b_pct}%</td>
                            <td>{exp.metrics.variant_a.requests}</td>
                            <td>{(exp.metrics.variant_a.success_rate * 100).toFixed(1)}%</td>
                            <td className="mono">{exp.metrics.variant_a.p95_latency_ms} ms</td>
                            <td className="mono">{formatInr(exp.metrics.variant_a.total_cost_inr)}</td>
                          </tr>
                          <tr>
                            <td><strong>B</strong></td>
                            <td className="mono">{exp.variant_b_provider}/{exp.variant_b_model}</td>
                            <td>{exp.traffic_b_pct}%</td>
                            <td>{exp.metrics.variant_b.requests}</td>
                            <td>{(exp.metrics.variant_b.success_rate * 100).toFixed(1)}%</td>
                            <td className="mono">{exp.metrics.variant_b.p95_latency_ms} ms</td>
                            <td className="mono">{formatInr(exp.metrics.variant_b.total_cost_inr)}</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="card">
            <h2 className="card-title">
              <span>Shadow Traffic Comparison Report</span>
              {shadowReport && (
                <span className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  {shadowReport.total_runs} runs · {(shadowReport.candidate_success_rate * 100).toFixed(1)}% ok · avg similarity {(shadowReport.avg_similarity_score * 100).toFixed(1)}%
                </span>
              )}
            </h2>
            {!shadowReport || shadowReport.comparisons.length === 0 ? (
              <EmptyState title="No shadow runs recorded yet" detail="Enable a shadow policy above and send non-streaming requests to compare candidate outputs." />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Primary</th>
                      <th>Candidate</th>
                      <th>Status</th>
                      <th>Similarity</th>
                      <th>Latency (Pri / Cand)</th>
                      <th>Time</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shadowReport.comparisons.map((c) => (
                      <tr key={c.request_id}>
                        <td className="mono">{c.primary_provider}/{c.primary_model}</td>
                        <td className="mono">{c.candidate_provider}/{c.candidate_model}</td>
                        <td><StatusBadge status={c.candidate_status} /></td>
                        <td className="mono">{(c.similarity_score * 100).toFixed(1)}%</td>
                        <td className="mono">{c.primary_latency_ms} ms / {c.candidate_latency_ms} ms</td>
                        <td>{formatTime(c.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      <form className="card" onSubmit={handleRunMcp} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <h2 className="card-title">
          <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Terminal size={16} /> MCP Server Tool Tester (<code>POST /mcp</code>)
          </span>
        </h2>
        <div className="form-grid">
          <div className="field">
            <label htmlFor="mcp-tool">MCP Tool</label>
            <select id="mcp-tool" className="select" value={mcpTool} onChange={(e) => setMcpTool(e.target.value)}>
              <option value="top_spending_team">top_spending_team ("Which team spent the most yesterday?")</option>
              <option value="team_spend_summary">team_spend_summary</option>
              <option value="provider_usage_breakdown">provider_usage_breakdown</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="mcp-period">Period</label>
            <select id="mcp-period" className="select" value={mcpPeriod} onChange={(e) => setMcpPeriod(e.target.value)}>
              <option value="yesterday">yesterday</option>
              <option value="today">today</option>
              <option value="last_7d">last_7d</option>
              <option value="last_30d">last_30d</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="mcp-tz">Timezone</label>
            <input id="mcp-tz" className="input mono" value={mcpTimezone} onChange={(e) => setMcpTimezone(e.target.value)} />
          </div>
        </div>
        <button type="submit" className="btn btn-primary" disabled={mcpRunning}>
          <Play size={14} /> {mcpRunning ? "Querying MCP..." : "Run MCP Tool"}
        </button>
        {mcpOutput && (
          <pre className="mono" style={{ margin: 0, padding: 12, borderRadius: 8, background: "#0f172a", color: "#e2e8f0", fontSize: 12, overflowX: "auto" }}>
            {mcpOutput}
          </pre>
        )}
      </form>
    </>
  );
}

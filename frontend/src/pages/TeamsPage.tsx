import { useEffect, useState, type FormEvent } from "react";
import { Copy, KeyRound, Plus, RotateCw, Trash2 } from "lucide-react";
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

interface TeamRow {
  id: string;
  name: string;
  slug: string;
  is_active: boolean;
  default_provider: string | null;
  default_model: string | null;
  routing_policy: string | null;
  rpm: number | null;
  budget_inr: string | null;
  token_budget: number | null;
  spent_inr: string;
  spent_tokens: number;
  blocked_topics: string[];
  guardrail_config: Record<string, unknown>;
  active_keys: number;
  created_at: string;
}

interface TeamKey {
  id: string;
  name: string;
  key_prefix: string;
  is_active: boolean;
  created_at: string;
  last_used_at: string | null;
}

interface TeamDetail extends TeamRow {
  keys: TeamKey[];
}

export function TeamsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [teams, setTeams] = useState<TeamRow[]>([]);
  const [selected, setSelected] = useState<TeamDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [issuedSecret, setIssuedSecret] = useState<string | null>(null);

  // Create form
  const [name, setName] = useState("");
  const [rpm, setRpm] = useState("60");
  const [budgetInr, setBudgetInr] = useState("500");
  const [tokenBudget, setTokenBudget] = useState("");
  const [policy, setPolicy] = useState("cheapest");
  const [blockedTopics, setBlockedTopics] = useState("");

  // Edit form
  const [editRpm, setEditRpm] = useState("");
  const [editBudget, setEditBudget] = useState("");
  const [editTokens, setEditTokens] = useState("");
  const [editPolicy, setEditPolicy] = useState("");
  const [editTopics, setEditTopics] = useState("");
  const [newKeyName, setNewKeyName] = useState("service-key");

  const loadTeams = async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await apiRequest<TeamRow[]>("/admin/v1/teams");
      setTeams(list);
      if (list.length > 0 && !selected) {
        await openDetail(list[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load teams.");
    } finally {
      setLoading(false);
    }
  };

  const openDetail = async (teamId: string) => {
    try {
      const detail = await apiRequest<TeamDetail>(`/admin/v1/teams/${teamId}`);
      setSelected(detail);
      setEditRpm(detail.rpm ? String(detail.rpm) : "");
      setEditBudget(detail.budget_inr ?? "");
      setEditTokens(detail.token_budget ? String(detail.token_budget) : "");
      setEditPolicy(detail.routing_policy ?? "");
      setEditTopics(detail.blocked_topics.join(", "));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load team details.");
    }
  };

  useEffect(() => {
    void loadTeams();
  }, []);

  const handleCreateTeam = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setIssuedSecret(null);
    try {
      const res = await apiRequest<{ id: string; api_key: string }>("/admin/v1/teams", {
        method: "POST",
        body: JSON.stringify({
          name: name.trim(),
          rpm: rpm ? Number(rpm) : null,
          budget_inr: budgetInr ? Number(budgetInr) : null,
          token_budget: tokenBudget ? Number(tokenBudget) : null,
          routing_policy: policy || null,
          blocked_topics: blockedTopics
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
        }),
      });
      setIssuedSecret(res.api_key);
      setName("");
      await loadTeams();
      await openDetail(res.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create team.");
    }
  };

  const handleUpdateTeam = async (e: FormEvent) => {
    e.preventDefault();
    if (!selected) return;
    setError(null);
    try {
      await apiRequest(`/admin/v1/teams/${selected.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          rpm: editRpm ? Number(editRpm) : null,
          budget_inr: editBudget ? Number(editBudget) : null,
          token_budget: editTokens ? Number(editTokens) : null,
          routing_policy: editPolicy || null,
          clear_routing_policy: editPolicy === "",
          clear_defaults: editPolicy !== "",
          blocked_topics: editTopics
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
        }),
      });
      await loadTeams();
      await openDetail(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update team.");
    }
  };

  const handleIssueKey = async () => {
    if (!selected) return;
    setError(null);
    try {
      const res = await apiRequest<{ api_key: string }>(`/admin/v1/teams/${selected.id}/keys`, {
        method: "POST",
        body: JSON.stringify({ name: newKeyName.trim() || "api-key" }),
      });
      setIssuedSecret(res.api_key);
      await openDetail(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to issue API key.");
    }
  };

  const handleRotateKey = async (keyId: string) => {
    if (!selected) return;
    setError(null);
    try {
      const res = await apiRequest<{ api_key: string }>(
        `/admin/v1/teams/${selected.id}/keys/${keyId}/rotate`,
        { method: "POST" },
      );
      setIssuedSecret(res.api_key);
      await openDetail(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to rotate key.");
    }
  };

  const handleRevokeKey = async (keyId: string) => {
    if (!selected) return;
    setError(null);
    try {
      await apiRequest(`/admin/v1/teams/${selected.id}/keys/${keyId}`, { method: "DELETE" });
      await openDetail(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to revoke key.");
    }
  };

  return (
    <>
      <PageHeader
        title="Teams & API Keys"
        subtitle="Manage product teams, monthly INR/token budgets, RPM limits, routing policies, and API key lifecycle."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {issuedSecret && (
        <div className="alert alert-success">
          <div>
            <strong>New API Key Created (shown once):</strong>{" "}
            <code className="mono">{issuedSecret}</code>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void navigator.clipboard.writeText(issuedSecret)}
          >
            <Copy size={13} /> Copy
          </button>
        </div>
      )}

      {isAdmin && (
        <form className="card" onSubmit={handleCreateTeam}>
          <h2 className="card-title">Create Team</h2>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="team-name">Team Name</label>
              <input
                id="team-name"
                className="input"
                placeholder="Checkout Platform"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="team-rpm">RPM Limit</label>
              <input
                id="team-rpm"
                type="number"
                min={1}
                className="input"
                value={rpm}
                onChange={(e) => setRpm(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="team-budget">Monthly Budget (INR)</label>
              <input
                id="team-budget"
                type="number"
                min={0}
                step="0.01"
                className="input"
                value={budgetInr}
                onChange={(e) => setBudgetInr(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="team-tokens">Token Budget (optional)</label>
              <input
                id="team-tokens"
                type="number"
                min={0}
                className="input"
                placeholder="Unlimited"
                value={tokenBudget}
                onChange={(e) => setTokenBudget(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="team-policy">Routing Policy</label>
              <select
                id="team-policy"
                className="select"
                value={policy}
                onChange={(e) => setPolicy(e.target.value)}
              >
                <option value="cheapest">cheapest</option>
                <option value="fastest">fastest</option>
                <option value="best">best</option>
                <option value="">Global default</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="team-topics">Blocked Topics (comma-separated)</label>
              <input
                id="team-topics"
                className="input"
                placeholder="crypto, gambling"
                value={blockedTopics}
                onChange={(e) => setBlockedTopics(e.target.value)}
              />
            </div>
          </div>
          <div style={{ marginTop: 12 }}>
            <button type="submit" className="btn btn-primary">
              <Plus size={14} /> Create Team & Issue Key
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <LoadingCard label="Loading teams..." />
      ) : teams.length === 0 ? (
        <EmptyState title="No teams yet" detail="Create your first product team above." />
      ) : (
        <div className="grid-2">
          <div className="card">
            <h2 className="card-title">Teams ({teams.length})</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Team</th>
                    <th>Routing</th>
                    <th>RPM</th>
                    <th>Spend / Budget</th>
                    <th>Keys</th>
                  </tr>
                </thead>
                <tbody>
                  {teams.map((t) => (
                    <tr
                      key={t.id}
                      onClick={() => void openDetail(t.id)}
                      style={{
                        cursor: "pointer",
                        background: selected?.id === t.id ? "var(--surface-muted)" : undefined,
                      }}
                    >
                      <td>
                        <div style={{ fontWeight: 600 }}>{t.name}</div>
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          {t.slug}
                        </div>
                      </td>
                      <td>
                        <span className="badge badge-neutral">
                          {t.routing_policy || t.default_model || "global"}
                        </span>
                      </td>
                      <td className="mono">{t.rpm ?? "∞"}</td>
                      <td className="mono">
                        {formatInr(t.spent_inr)} / {t.budget_inr ? formatInr(t.budget_inr) : "∞"}
                      </td>
                      <td className="mono">{t.active_keys}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {selected && (
            <div className="card" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div>
                  <h2 style={{ margin: 0, fontSize: 16 }}>{selected.name}</h2>
                  <div className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    {selected.id}
                  </div>
                </div>
                <StatusBadge status={selected.is_active ? "active" : "inactive"} />
              </div>

              {isAdmin && (
                <form onSubmit={handleUpdateTeam} className="form-grid">
                  <div className="field">
                    <label>RPM</label>
                    <input
                      type="number"
                      className="input"
                      value={editRpm}
                      onChange={(e) => setEditRpm(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>Monthly Budget (INR)</label>
                    <input
                      type="number"
                      step="0.01"
                      className="input"
                      value={editBudget}
                      onChange={(e) => setEditBudget(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>Token Budget</label>
                    <input
                      type="number"
                      className="input"
                      value={editTokens}
                      onChange={(e) => setEditTokens(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>Routing Policy</label>
                    <select
                      className="select"
                      value={editPolicy}
                      onChange={(e) => setEditPolicy(e.target.value)}
                    >
                      <option value="">Global default</option>
                      <option value="cheapest">cheapest</option>
                      <option value="fastest">fastest</option>
                      <option value="best">best</option>
                    </select>
                  </div>
                  <div className="field" style={{ gridColumn: "1 / -1" }}>
                    <label>Blocked Topics</label>
                    <input
                      className="input"
                      value={editTopics}
                      onChange={(e) => setEditTopics(e.target.value)}
                    />
                  </div>
                  <div style={{ gridColumn: "1 / -1" }}>
                    <button type="submit" className="btn btn-secondary btn-sm">
                      Save Team Configuration
                    </button>
                  </div>
                </form>
              )}

              <div>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    marginBottom: 8,
                  }}
                >
                  <strong style={{ fontSize: 13 }}>API Keys</strong>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input
                      className="input"
                      style={{ width: 140, padding: "4px 8px" }}
                      value={newKeyName}
                      onChange={(e) => setNewKeyName(e.target.value)}
                      placeholder="Key label"
                    />
                    <button type="button" className="btn btn-primary btn-sm" onClick={handleIssueKey}>
                      <KeyRound size={13} /> Issue Key
                    </button>
                  </div>
                </div>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Name</th>
                        <th>Prefix</th>
                        <th>Status</th>
                        <th>Last Used</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selected.keys.map((k) => (
                        <tr key={k.id}>
                          <td>{k.name}</td>
                          <td className="mono">tap_{k.key_prefix}_…</td>
                          <td>
                            <StatusBadge status={k.is_active ? "active" : "revoked"} />
                          </td>
                          <td style={{ fontSize: 12, color: "var(--text-muted)" }}>
                            {formatTime(k.last_used_at)}
                          </td>
                          <td style={{ display: "flex", gap: 6 }}>
                            {k.is_active && (
                              <>
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-sm"
                                  onClick={() => void handleRotateKey(k.id)}
                                  title="Rotate key"
                                >
                                  <RotateCw size={12} /> Rotate
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-ghost btn-sm"
                                  onClick={() => void handleRevokeKey(k.id)}
                                  title="Revoke key"
                                >
                                  <Trash2 size={12} />
                                </button>
                              </>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </>
  );
}

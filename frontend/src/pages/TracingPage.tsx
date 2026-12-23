import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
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

interface TraceItem {
  id: string;
  team_name: string;
  client_request_id: string;
  stream: boolean;
  status: string;
  requested_model: string | null;
  provider: string | null;
  model: string | null;
  latency_ms: number | null;
  cache_hit: boolean;
  cache_type: string | null;
  fallback_used: boolean;
  guardrail_action: string | null;
  error_code: string | null;
  total_tokens: number | null;
  cost_inr: string | null;
  created_at: string;
}

interface TraceDetail extends TraceItem {
  attempts: {
    id: string;
    attempt_number: number;
    provider: string;
    model: string;
    status: string;
    error_kind: string | null;
    input_tokens: number | null;
    output_tokens: number | null;
    total_tokens: number | null;
    cost_inr: string | null;
    cost_basis: string;
  }[];
  guardrail_events: {
    id: string;
    event_type: string;
    action: string;
    summary: Record<string, unknown>;
  }[];
}

export function TracingPage() {
  const [items, setItems] = useState<TraceItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [statusFilter, setStatusFilter] = useState("");
  const [providerFilter, setProviderFilter] = useState("");
  const [detail, setDetail] = useState<TraceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const limit = 25;

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const q = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      if (statusFilter) q.set("status", statusFilter);
      if (providerFilter) q.set("provider", providerFilter);
      const res = await apiRequest<{ total: number; items: TraceItem[] }>(
        `/admin/v1/traces?${q.toString()}`,
      );
      setTotal(res.total);
      setItems(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load traces.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [offset, statusFilter, providerFilter]);

  const openDetail = async (id: string) => {
    try {
      setDetail(await apiRequest<TraceDetail>(`/admin/v1/traces/${id}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load trace details.");
    }
  };

  return (
    <>
      <PageHeader
        title="Request Traces"
        subtitle="Inspect every gateway request, upstream provider attempts, fallback chains, cache hits, and guardrail actions."
        actions={
          <>
            <select
              className="select"
              style={{ width: "auto" }}
              value={providerFilter}
              onChange={(e) => {
                setOffset(0);
                setProviderFilter(e.target.value);
              }}
            >
              <option value="">All providers</option>
              <option value="openai">openai</option>
              <option value="groq">groq</option>
              <option value="anthropic">anthropic</option>
              <option value="gemini">gemini</option>
              <option value="mistral">mistral</option>
              <option value="cache">cache</option>
            </select>
            <select
              className="select"
              style={{ width: "auto" }}
              value={statusFilter}
              onChange={(e) => {
                setOffset(0);
                setStatusFilter(e.target.value);
              }}
            >
              <option value="">All statuses</option>
              <option value="succeeded">succeeded</option>
              <option value="failed">failed</option>
              <option value="interrupted">interrupted</option>
            </select>
          </>
        }
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {loading && items.length === 0 ? (
        <LoadingCard label="Loading request traces..." />
      ) : items.length === 0 ? (
        <EmptyState
          title="No matching traces"
          detail="Adjust filters or send requests through /v1/chat/completions."
        />
      ) : (
        <div className="card">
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
                  <th>Time</th>
                </tr>
              </thead>
              <tbody>
                {items.map((t) => (
                  <tr
                    key={t.id}
                    onClick={() => void openDetail(t.id)}
                    style={{ cursor: "pointer" }}
                  >
                    <td className="mono" style={{ fontSize: 12 }}>
                      {t.client_request_id}
                    </td>
                    <td>{t.team_name}</td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {t.provider || "—"} / {t.model || "—"}
                    </td>
                    <td>
                      <StatusBadge status={t.status} />
                    </td>
                    <td>
                      {t.cache_hit && (
                        <span className="badge badge-info">cache:{t.cache_type}</span>
                      )}{" "}
                      {t.fallback_used && <span className="badge badge-warning">fallback</span>}{" "}
                      {t.guardrail_action && (
                        <span className="badge badge-neutral">{t.guardrail_action}</span>
                      )}
                    </td>
                    <td className="mono">{t.latency_ms !== null ? `${t.latency_ms} ms` : "—"}</td>
                    <td className="mono">{t.total_tokens ?? "—"}</td>
                    <td className="mono">{formatInr(t.cost_inr)}</td>
                    <td style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {formatTime(t.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginTop: 12,
            }}
          >
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              Showing {offset + 1}–{Math.min(offset + limit, total)} of {total}
            </span>
            <div style={{ display: "flex", gap: 6 }}>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
              >
                <ChevronLeft size={14} /> Prev
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={offset + limit >= total}
                onClick={() => setOffset(offset + limit)}
              >
                Next <ChevronRight size={14} />
              </button>
            </div>
          </div>
        </div>
      )}

      {detail && (
        <div className="drawer-backdrop" onClick={() => setDetail(null)}>
          <div className="drawer" onClick={(e) => e.stopPropagation()}>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: 16,
              }}
            >
              <div>
                <h2 style={{ margin: 0, fontSize: 17 }}>Trace Detail</h2>
                <div className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  {detail.id}
                </div>
              </div>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDetail(null)}>
                <X size={16} />
              </button>
            </div>

            <div className="grid-kpi" style={{ marginBottom: 16 }}>
              <div className="card">
                <div className="kpi-label">Status</div>
                <div style={{ marginTop: 6 }}>
                  <StatusBadge status={detail.status} />
                </div>
              </div>
              <div className="card">
                <div className="kpi-label">Latency</div>
                <div style={{ fontWeight: 700, marginTop: 6 }}>
                  {detail.latency_ms !== null ? `${detail.latency_ms} ms` : "—"}
                </div>
              </div>
              <div className="card">
                <div className="kpi-label">Cost</div>
                <div style={{ fontWeight: 700, marginTop: 6 }}>{formatInr(detail.cost_inr)}</div>
              </div>
            </div>

            <h3 style={{ fontSize: 14, margin: "16px 0 8px" }}>
              Provider Attempts ({detail.attempts.length})
            </h3>
            {detail.attempts.length === 0 ? (
              <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
                No provider attempts (served from cache or rejected pre-dispatch).
              </div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Provider</th>
                      <th>Model</th>
                      <th>Status</th>
                      <th>Tokens</th>
                      <th>Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.attempts.map((a) => (
                      <tr key={a.id}>
                        <td className="mono">{a.attempt_number}</td>
                        <td>{a.provider}</td>
                        <td className="mono">{a.model}</td>
                        <td>
                          <StatusBadge status={a.status} />
                          {a.error_kind && (
                            <div className="mono" style={{ fontSize: 11, color: "var(--danger)" }}>
                              {a.error_kind}
                            </div>
                          )}
                        </td>
                        <td className="mono">{a.total_tokens ?? "—"}</td>
                        <td className="mono">{formatInr(a.cost_inr)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {detail.guardrail_events.length > 0 && (
              <>
                <h3 style={{ fontSize: 14, margin: "16px 0 8px" }}>Guardrail Events</h3>
                <pre className="code-block">
                  {JSON.stringify(detail.guardrail_events, null, 2)}
                </pre>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}

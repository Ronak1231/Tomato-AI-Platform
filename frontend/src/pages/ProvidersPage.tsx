import { useEffect, useState } from "react";
import { apiRequest } from "../api/client";
import { useAuth } from "../context/AuthContext";
import {
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
} from "../components/UiPrimitives";

interface ProviderInfo {
  provider: string;
  configured: boolean;
  is_enabled: boolean;
  active_in_gateway: boolean;
  breaker_state: string;
  base_url: string;
  models: string[];
  catalog: Record<
    string,
    {
      tools?: boolean;
      input_inr_per_mtok?: string | number;
      output_inr_per_mtok?: string | number;
      speed_rank?: number;
      quality_rank?: number;
    }
  >;
}

interface ProvidersPayload {
  global_routing_policy: string | null;
  global_default_provider: string | null;
  global_default_model: string | null;
  providers: ProviderInfo[];
}

export function ProvidersPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [data, setData] = useState<ProvidersPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiRequest<ProvidersPayload>("/admin/v1/providers");
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load providers.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const toggleProvider = async (p: ProviderInfo) => {
    setError(null);
    setNotice(null);
    try {
      await apiRequest(`/admin/v1/providers/${p.provider}`, {
        method: "PUT",
        body: JSON.stringify({
          is_enabled: !p.is_enabled,
          base_url: p.base_url,
          models: p.models,
          catalog: p.catalog,
        }),
      });
      setNotice(`Updated configuration for ${p.provider}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update provider.");
    }
  };

  return (
    <>
      <PageHeader
        title="Providers & Model Catalog"
        subtitle="Provider readiness, circuit breakers, routing catalog rankings, and INR per-million-token pricing. Provider secrets remain isolated on the server."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      {notice && <div className="alert alert-success">{notice}</div>}

      {loading && !data ? (
        <LoadingCard label="Loading providers..." />
      ) : data ? (
        <>
          <div className="card" style={{ display: "flex", gap: 24, flexWrap: "wrap" }}>
            <div>
              <div className="kpi-label">Global Routing Policy</div>
              <div style={{ fontWeight: 700, marginTop: 4 }}>
                {data.global_routing_policy || "None (explicit / default)"}
              </div>
            </div>
            <div>
              <div className="kpi-label">Global Default Provider</div>
              <div style={{ fontWeight: 700, marginTop: 4 }}>
                {data.global_default_provider || "First active"}
              </div>
            </div>
            <div>
              <div className="kpi-label">Global Default Model</div>
              <div className="mono" style={{ fontWeight: 600, marginTop: 4 }}>
                {data.global_default_model || "First configured"}
              </div>
            </div>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            {data.providers.map((p) => (
              <div className="card" key={p.provider}>
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    flexWrap: "wrap",
                    gap: 10,
                    marginBottom: 12,
                  }}
                >
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <strong style={{ fontSize: 16, textTransform: "capitalize" }}>
                        {p.provider}
                      </strong>
                      <StatusBadge status={p.active_in_gateway ? "active" : "inactive"} />
                      <StatusBadge status={p.breaker_state} />
                      <span className="badge badge-neutral">
                        {p.configured ? "Key configured" : "No API key"}
                      </span>
                    </div>
                    <div className="mono" style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 4 }}>
                      {p.base_url}
                    </div>
                  </div>
                  {isAdmin && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => void toggleProvider(p)}
                    >
                      {p.is_enabled ? "Disable" : "Enable"}
                    </button>
                  )}
                </div>

                {p.models.length === 0 ? (
                  <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
                    No models configured for {p.provider}.
                  </div>
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Model ID</th>
                          <th>Tools</th>
                          <th>Input (INR / 1M)</th>
                          <th>Output (INR / 1M)</th>
                          <th>Speed Rank</th>
                          <th>Quality Rank</th>
                        </tr>
                      </thead>
                      <tbody>
                        {p.models.map((m) => {
                          const meta = p.catalog[m] || {};
                          return (
                            <tr key={m}>
                              <td className="mono">{m}</td>
                              <td>{meta.tools ? "Yes" : "No"}</td>
                              <td className="mono">{meta.input_inr_per_mtok ?? "—"}</td>
                              <td className="mono">{meta.output_inr_per_mtok ?? "—"}</td>
                              <td className="mono">{meta.speed_rank ?? "—"}</td>
                              <td className="mono">{meta.quality_rank ?? "—"}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            ))}
          </div>
        </>
      ) : null}
    </>
  );
}

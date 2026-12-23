import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { apiRequest } from "../api/client";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
} from "../components/UiPrimitives";

interface CacheStatsPayload {
  enabled: boolean;
  ttl_seconds: number;
  similarity_threshold: number;
  total_entries: number;
  total_hits: number;
  teams: { team_id: string; team_name: string; entries: number; hits: number }[];
}

export function CachePage() {
  const [data, setData] = useState<CacheStatsPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await apiRequest<CacheStatsPayload>("/admin/v1/cache/stats"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load cache stats.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const invalidate = async (teamId?: string) => {
    setError(null);
    setNotice(null);
    try {
      const q = teamId ? `?team_id=${teamId}` : "";
      const res = await apiRequest<{ deleted_entries: number }>(`/admin/v1/cache/invalidate${q}`, {
        method: "POST",
      });
      setNotice(`Invalidated ${res.deleted_entries} cached entries.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cache invalidation failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="Semantic Cache"
        subtitle="Team-isolated Redis exact match and PostgreSQL pgvector similarity cache with identifier mismatch protection."
        actions={
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void invalidate()}
          >
            <Trash2 size={14} /> Invalidate All Accessible
          </button>
        }
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      {notice && <div className="alert alert-success">{notice}</div>}

      {loading && !data ? (
        <LoadingCard label="Loading semantic cache statistics..." />
      ) : data ? (
        <>
          <div className="grid-kpi">
            <div className="card">
              <div className="kpi-label">Cache Status</div>
              <div style={{ marginTop: 8 }}>
                <StatusBadge status={data.enabled ? "active" : "inactive"} />
              </div>
              <div className="kpi-meta">TTL: {data.ttl_seconds}s</div>
            </div>
            <div className="card">
              <div className="kpi-label">Similarity Threshold</div>
              <div className="kpi-value">{data.similarity_threshold}</div>
              <div className="kpi-meta">Cosine threshold (temp ≤ 0.3)</div>
            </div>
            <div className="card">
              <div className="kpi-label">Active Cached Entries</div>
              <div className="kpi-value">{data.total_entries}</div>
              <div className="kpi-meta">PII-redacted before storage</div>
            </div>
            <div className="card">
              <div className="kpi-label">Total Cache Hits</div>
              <div className="kpi-value">{data.total_hits}</div>
              <div className="kpi-meta">Zero INR billed on cache hits</div>
            </div>
          </div>

          <div className="card">
            <h2 className="card-title">Team Cache Partitions</h2>
            {data.teams.length === 0 ? (
              <EmptyState title="No teams" detail="No teams available to inspect cache." />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Team</th>
                      <th>Active Entries</th>
                      <th>Cache Hits</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.teams.map((t) => (
                      <tr key={t.team_id}>
                        <td style={{ fontWeight: 600 }}>{t.team_name}</td>
                        <td className="mono">{t.entries}</td>
                        <td className="mono">{t.hits}</td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => void invalidate(t.team_id)}
                          >
                            Purge Team Cache
                          </button>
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

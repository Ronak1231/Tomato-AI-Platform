import { useEffect, useState } from "react";
import { apiRequest } from "../api/client";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
  formatTime,
} from "../components/UiPrimitives";

interface GuardrailEventsPayload {
  guardrails_enabled: boolean;
  redact_pii: boolean;
  events: {
    id: string;
    team_id: string | null;
    request_id: string | null;
    event_type: string;
    action: string;
    summary: Record<string, unknown>;
    created_at: string;
  }[];
}

export function GuardrailsPage() {
  const [data, setData] = useState<GuardrailEventsPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        setData(await apiRequest<GuardrailEventsPayload>("/admin/v1/guardrails/events"));
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load guardrails.");
      } finally {
        setLoading(false);
      }
    };
    void load();
  }, []);

  return (
    <>
      <PageHeader
        title="Guardrails & Content Security"
        subtitle="Pre-provider PII redaction (email, phone, Aadhaar, PAN), blocked topics, heuristic prompt-injection checks, and JSON Schema repair."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {loading && !data ? (
        <LoadingCard label="Loading guardrail events..." />
      ) : data ? (
        <>
          <div className="grid-kpi">
            <div className="card">
              <div className="kpi-label">Guardrails Engine</div>
              <div style={{ marginTop: 8 }}>
                <StatusBadge status={data.guardrails_enabled ? "active" : "inactive"} />
              </div>
              <div className="kpi-meta">Runs before cache & provider calls</div>
            </div>
            <div className="card">
              <div className="kpi-label">PII Redaction</div>
              <div style={{ marginTop: 8 }}>
                <StatusBadge status={data.redact_pii ? "active" : "inactive"} />
              </div>
              <div className="kpi-meta">Email, Phone, Aadhaar, PAN</div>
            </div>
            <div className="card">
              <div className="kpi-label">JSON Schema Auto-Repair</div>
              <div className="kpi-value">1 Retry</div>
              <div className="kpi-meta">Enforced on json_schema / json_object</div>
            </div>
            <div className="card">
              <div className="kpi-label">Recorded Events</div>
              <div className="kpi-value">{data.events.length}</div>
              <div className="kpi-meta">Raw PII is never stored in logs</div>
            </div>
          </div>

          <div className="card">
            <h2 className="card-title">Security & Guardrail Event History</h2>
            {data.events.length === 0 ? (
              <EmptyState
                title="No guardrail events"
                detail="PII redactions, blocked topics, prompt-injection detections, and schema repairs appear here."
              />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Event Type</th>
                      <th>Action</th>
                      <th>Request ID</th>
                      <th>Metadata</th>
                      <th>Timestamp</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.events.map((ev) => (
                      <tr key={ev.id}>
                        <td className="mono">{ev.event_type}</td>
                        <td>
                          <StatusBadge status={ev.action} />
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {ev.request_id || "—"}
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {JSON.stringify(ev.summary)}
                        </td>
                        <td style={{ fontSize: 12, color: "var(--text-muted)" }}>
                          {formatTime(ev.created_at)}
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

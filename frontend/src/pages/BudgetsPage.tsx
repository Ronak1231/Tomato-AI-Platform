import { useEffect, useState } from "react";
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

interface BudgetsPayload {
  budget_month: string;
  currency: string;
  teams: {
    team_id: string;
    team_name: string;
    budget_inr: string | null;
    spent_inr: string;
    token_budget: number | null;
    spent_tokens: number;
  }[];
  events: {
    id: string;
    team_id: string;
    event_type: string;
    amount_inr: string;
    tokens: number;
    created_at: string;
  }[];
}

export function BudgetsPage() {
  const [data, setData] = useState<BudgetsPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        setData(await apiRequest<BudgetsPayload>("/admin/v1/budgets"));
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load budgets.");
      } finally {
        setLoading(false);
      }
    };
    void load();
  }, []);

  return (
    <>
      <PageHeader
        title="Monthly Budgets (IST)"
        subtitle="Atomic monthly INR and token budget enforcement, remaining balances, and threshold alerts."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {loading && !data ? (
        <LoadingCard label="Loading budgets..." />
      ) : data ? (
        <>
          <div className="card">
            <h2 className="card-title">
              Team Balances — Month {data.budget_month}
            </h2>
            {data.teams.length === 0 ? (
              <EmptyState title="No teams" detail="Create a team to track monthly budgets." />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Team</th>
                      <th>Spent (INR)</th>
                      <th>Monthly Limit</th>
                      <th>Remaining</th>
                      <th>Utilization</th>
                      <th>Tokens</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.teams.map((t) => {
                      const limit = t.budget_inr ? Number(t.budget_inr) : null;
                      const spent = Number(t.spent_inr);
                      const remaining = limit !== null ? Math.max(0, limit - spent) : null;
                      const pct = limit && limit > 0 ? Math.min(100, (spent / limit) * 100) : 0;
                      return (
                        <tr key={t.team_id}>
                          <td style={{ fontWeight: 600 }}>{t.team_name}</td>
                          <td className="mono">{formatInr(t.spent_inr)}</td>
                          <td className="mono">
                            {t.budget_inr ? formatInr(t.budget_inr) : "Unlimited"}
                          </td>
                          <td className="mono">
                            {remaining !== null ? formatInr(remaining) : "—"}
                          </td>
                          <td style={{ minWidth: 160 }}>
                            {limit !== null ? (
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <div className="bar-track">
                                  <div
                                    className="bar-fill"
                                    style={{
                                      width: `${pct}%`,
                                      background:
                                        pct >= 95
                                          ? "var(--danger)"
                                          : pct >= 80
                                            ? "var(--warning)"
                                            : "var(--success)",
                                    }}
                                  />
                                </div>
                                <span className="mono" style={{ fontSize: 12 }}>
                                  {pct.toFixed(0)}%
                                </span>
                              </div>
                            ) : (
                              "—"
                            )}
                          </td>
                          <td className="mono">
                            {t.spent_tokens.toLocaleString()}
                            {t.token_budget ? ` / ${t.token_budget.toLocaleString()}` : ""}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <h2 className="card-title">Recent Budget Events</h2>
            {data.events.length === 0 ? (
              <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
                No budget limit events recorded yet.
              </div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Event</th>
                      <th>Team ID</th>
                      <th>Amount (INR)</th>
                      <th>Tokens</th>
                      <th>Timestamp</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.events.map((e) => (
                      <tr key={e.id}>
                        <td>
                          <StatusBadge status={e.event_type} />
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {e.team_id}
                        </td>
                        <td className="mono">{formatInr(e.amount_inr)}</td>
                        <td className="mono">{e.tokens.toLocaleString()}</td>
                        <td style={{ fontSize: 12, color: "var(--text-muted)" }}>
                          {formatTime(e.created_at)}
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

import { useEffect, useState } from "react";
import { apiRequest } from "../api/client";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  formatInr,
} from "../components/UiPrimitives";

interface UsageAnalytics {
  currency: string;
  days: number;
  by_model: {
    provider: string;
    model: string;
    attempts: number;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    cost_inr: string;
  }[];
  by_team: {
    team_id: string;
    team_name: string;
    budget_inr: string | null;
    token_budget: number | null;
    total_tokens: number;
    cost_inr: string;
  }[];
}

export function UsagePage() {
  const [data, setData] = useState<UsageAnalytics | null>(null);
  const [days, setDays] = useState(30);
  const [provider, setProvider] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        const q = new URLSearchParams({ days: String(days) });
        if (provider) q.set("provider", provider);
        const res = await apiRequest<UsageAnalytics>(`/admin/v1/usage?${q.toString()}`);
        setData(res);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load usage analytics.");
      } finally {
        setLoading(false);
      }
    };
    void load();
  }, [days, provider]);

  return (
    <>
      <PageHeader
        title="Usage & Cost Analytics"
        subtitle="Provider, model, and team token and INR expenditure breakdown."
        actions={
          <>
            <select
              className="select"
              style={{ width: "auto" }}
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
            >
              <option value="">All providers</option>
              <option value="openai">OpenAI</option>
              <option value="groq">Groq</option>
              <option value="anthropic">Anthropic</option>
              <option value="gemini">Gemini</option>
              <option value="mistral">Mistral</option>
            </select>
            <select
              className="select"
              style={{ width: "auto" }}
              value={days}
              onChange={(e) => setDays(Number(e.target.value))}
            >
              <option value={7}>Last 7 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </select>
          </>
        }
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {loading && !data ? (
        <LoadingCard label="Loading usage analytics..." />
      ) : data ? (
        <div className="grid-2">
          <div className="card">
            <h2 className="card-title">Provider & Model Breakdown</h2>
            {data.by_model.length === 0 ? (
              <EmptyState title="No usage data" detail="No provider attempts in this period." />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Provider</th>
                      <th>Model</th>
                      <th>Attempts</th>
                      <th>Input</th>
                      <th>Output</th>
                      <th>Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.by_model.map((m) => (
                      <tr key={`${m.provider}-${m.model}`}>
                        <td>{m.provider}</td>
                        <td className="mono">{m.model}</td>
                        <td className="mono">{m.attempts}</td>
                        <td className="mono">{m.input_tokens.toLocaleString()}</td>
                        <td className="mono">{m.output_tokens.toLocaleString()}</td>
                        <td className="mono">{formatInr(m.cost_inr)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <h2 className="card-title">Team Expenditure</h2>
            {data.by_team.length === 0 ? (
              <EmptyState title="No team usage" detail="No team requests recorded in this period." />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Team</th>
                      <th>Tokens</th>
                      <th>Spend</th>
                      <th>Budget</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.by_team.map((t) => (
                      <tr key={t.team_id}>
                        <td style={{ fontWeight: 600 }}>{t.team_name}</td>
                        <td className="mono">{t.total_tokens.toLocaleString()}</td>
                        <td className="mono">{formatInr(t.cost_inr)}</td>
                        <td className="mono">
                          {t.budget_inr ? formatInr(t.budget_inr) : "Unlimited"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </>
  );
}

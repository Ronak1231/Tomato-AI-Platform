import { useEffect, useState, type FormEvent } from "react";
import { Eye, Play, Plus, Sparkles } from "lucide-react";
import { apiRequest } from "../api/client";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
  formatInr,
} from "../components/UiPrimitives";

interface Dataset {
  id: string;
  name: string;
  item_count: number;
  created_at: string;
}

interface PromptOption {
  id: string;
  name: string;
  slug: string;
  version_count: number;
}

interface EvalRunSummaryItem {
  model: string;
  prompt_version: number | null;
  total: number;
  passed: number;
  accuracy: number;
  avg_score: number;
  avg_latency_ms: number;
  total_cost_inr: string;
  total_tokens: number;
}

interface EvalRun {
  id: string;
  name: string;
  status: string;
  models: string[];
  summary: Record<string, EvalRunSummaryItem>;
  created_at: string;
}

interface EvalRunResultRow {
  id: string;
  item_index: number;
  model: string;
  prompt_version: number | null;
  output_text: string | null;
  expected_text: string | null;
  passed: boolean;
  score: number;
  latency_ms: number;
  cost_inr: string | null;
  tokens: number | null;
  error: string | null;
}

interface EvalRunDetail extends EvalRun {
  results: EvalRunResultRow[];
}

const DEFAULT_EVAL_ITEMS = [
  {
    input:
      "Order arrived 55 minutes late and cold (₹649, day 0). Should we approve or decline a refund? Reply starting with APPROVE or DECLINE.",
    expected: "approve",
  },
  {
    input:
      "Customer changed mind 45 days after delivery (outside 14-day policy). Should we approve or decline a refund? Reply starting with APPROVE or DECLINE.",
    expected: "decline",
  },
];

const QUICK_EVAL_PRESETS = [
  {
    label: "Run Quick Refund Triage (2 items)",
    datasetName: "Quick Refund Triage QA",
    runName: "Quick Refund Triage Check",
    models: ["auto"],
    items: DEFAULT_EVAL_ITEMS,
  },
  {
    label: "Run Policy & Math Sanity Check (2 items)",
    datasetName: "Quick Math & Policy Check",
    runName: "Quick Accuracy Sanity Check",
    models: ["auto"],
    items: [
      {
        input: "What is 25 + 17? Reply with just the number.",
        expected: "42",
      },
      {
        input:
          "Customer paid ₹12,999 for an Espresso Machine that failed on day 3 (>₹2,000 limit). Should the bot auto-refund or escalate? Reply with one word: ESCALATE or REFUND.",
        expected: "escalate",
      },
    ],
  },
];

const MODEL_SUGGESTIONS = [
  "auto",
  "openai/gpt-oss-20b,llama-3.3-70b-versatile",
  "openai/gpt-oss-20b,gemini-2.0-flash",
];

export function EvaluationsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [prompts, setPrompts] = useState<PromptOption[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [selectedRun, setSelectedRun] = useState<EvalRunDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Create dataset
  const [dsName, setDsName] = useState("Refund Policy QA");
  const [dsItemsJson, setDsItemsJson] = useState(JSON.stringify(DEFAULT_EVAL_ITEMS, null, 2));

  // Run eval
  const [runName, setRunName] = useState("Baseline Model Comparison");
  const [datasetId, setDatasetId] = useState("");
  const [promptId, setPromptId] = useState("");
  const [promptVersionsText, setPromptVersionsText] = useState("");
  const [modelsText, setModelsText] = useState("auto");

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [ds, r, p] = await Promise.all([
        apiRequest<Dataset[]>("/admin/v1/evaluations/datasets"),
        apiRequest<EvalRun[]>("/admin/v1/evaluations/runs"),
        apiRequest<PromptOption[]>("/admin/v1/prompts").catch(() => [] as PromptOption[]),
      ]);
      setDatasets(ds);
      setRuns(r);
      setPrompts(p);
      if (ds.length > 0 && !datasetId) setDatasetId(ds[0].id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load evaluations.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const openRunDetail = async (id: string) => {
    setError(null);
    try {
      const detail = await apiRequest<EvalRunDetail>(`/admin/v1/evaluations/runs/${id}`);
      setSelectedRun(detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load run details.");
    }
  };

  const createDataset = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const items = JSON.parse(dsItemsJson);
      const res = await apiRequest<{ id: string }>("/admin/v1/evaluations/datasets", {
        method: "POST",
        body: JSON.stringify({ name: dsName.trim(), items }),
      });
      setDatasetId(res.id);
      setNotice(`Saved dataset "${dsName.trim()}". Click Execute Evaluation to run it.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Invalid dataset payload.");
    }
  };

  const triggerRun = async (e: FormEvent) => {
    e.preventDefault();
    if (!datasetId) {
      setError("Select or create a dataset first.");
      return;
    }
    setRunning(true);
    setError(null);
    setNotice(null);
    try {
      const versions = promptVersionsText
        .split(",")
        .map((v) => Number(v.trim()))
        .filter((n) => Number.isInteger(n) && n > 0);
      const res = await apiRequest<{ id: string; status: string }>("/admin/v1/evaluations/runs", {
        method: "POST",
        body: JSON.stringify({
          dataset_id: datasetId,
          name: runName.trim(),
          prompt_id: promptId || null,
          prompt_versions: promptId ? versions : [],
          models: modelsText
            .split(",")
            .map((m) => m.trim())
            .filter(Boolean),
        }),
      });
      setNotice(`Evaluation "${runName.trim()}" completed.`);
      await load();
      if (res.id) {
        await openRunDetail(res.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Evaluation run failed.");
    } finally {
      setRunning(false);
    }
  };

  const runQuickPreset = async (preset: (typeof QUICK_EVAL_PRESETS)[number]) => {
    setRunning(true);
    setError(null);
    setNotice(null);
    try {
      const ds = await apiRequest<{ id: string }>("/admin/v1/evaluations/datasets", {
        method: "POST",
        body: JSON.stringify({ name: preset.datasetName, items: preset.items }),
      });
      setDatasetId(ds.id);
      setDsName(preset.datasetName);
      setDsItemsJson(JSON.stringify(preset.items, null, 2));
      const run = await apiRequest<{ id: string }>("/admin/v1/evaluations/runs", {
        method: "POST",
        body: JSON.stringify({
          dataset_id: ds.id,
          name: preset.runName,
          models: preset.models,
        }),
      });
      setNotice(`Quick evaluation "${preset.runName}" finished — inspect each item output below.`);
      await load();
      if (run.id) {
        await openRunDetail(run.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Quick evaluation failed.");
    } finally {
      setRunning(false);
    }
  };

  return (
    <>
      <PageHeader
        title="Evaluations"
        subtitle="Create golden datasets, compare models and prompt versions on accuracy, latency, and INR cost, and inspect per-item outputs."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />
      {notice && (
        <div className="alert alert-success">
          <span>{notice}</span>
        </div>
      )}

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <div style={{ fontSize: 13, fontWeight: 600, display: "flex", alignItems: "center", gap: 6 }}>
            <Sparkles size={15} /> Quick Sample Evaluations (1-Click for New Users)
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {QUICK_EVAL_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={running}
                onClick={() => void runQuickPreset(preset)}
              >
                <Play size={13} /> {running ? "Running..." : preset.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="grid-2">
        <form className="card" onSubmit={createDataset}>
          <h2 className="card-title">Create Evaluation Dataset</h2>
          <div className="field" style={{ marginBottom: 10 }}>
            <label htmlFor="ds-name">Dataset Name</label>
            <input
              id="ds-name"
              className="input"
              value={dsName}
              onChange={(e) => setDsName(e.target.value)}
              required
            />
          </div>
          <div className="field" style={{ marginBottom: 12 }}>
            <label htmlFor="ds-items">Items JSON (input, expected keyword)</label>
            <textarea
              id="ds-items"
              className="textarea"
              value={dsItemsJson}
              onChange={(e) => setDsItemsJson(e.target.value)}
              required
            />
          </div>
          <button type="submit" className="btn btn-secondary">
            <Plus size={14} /> Save Dataset
          </button>
        </form>

        <form className="card" onSubmit={triggerRun}>
          <h2 className="card-title">Run Evaluation</h2>
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div className="field">
              <label htmlFor="run-name">Run Name</label>
              <input
                id="run-name"
                className="input"
                value={runName}
                onChange={(e) => setRunName(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="run-ds">Dataset</label>
              <select
                id="run-ds"
                className="select"
                value={datasetId}
                onChange={(e) => setDatasetId(e.target.value)}
              >
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ({d.item_count} items)
                  </option>
                ))}
              </select>
            </div>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="run-prompt">Prompt Template (optional)</label>
                <select
                  id="run-prompt"
                  className="select"
                  value={promptId}
                  onChange={(e) => setPromptId(e.target.value)}
                >
                  <option value="">Raw dataset input (no prompt)</option>
                  {prompts.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.version_count} versions)
                    </option>
                  ))}
                </select>
              </div>
              {promptId && (
                <div className="field">
                  <label htmlFor="run-pvers">Versions (e.g. 1,2)</label>
                  <input
                    id="run-pvers"
                    className="input mono"
                    placeholder="all versions"
                    value={promptVersionsText}
                    onChange={(e) => setPromptVersionsText(e.target.value)}
                  />
                </div>
              )}
            </div>
            <div className="field">
              <label htmlFor="run-models">Models (comma-separated)</label>
              <input
                id="run-models"
                className="input mono"
                value={modelsText}
                onChange={(e) => setModelsText(e.target.value)}
                required
              />
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                {MODEL_SUGGESTIONS.map((m) => (
                  <button
                    key={m}
                    type="button"
                    className={`btn btn-sm ${modelsText === m ? "btn-primary" : "btn-secondary"}`}
                    onClick={() => setModelsText(m)}
                  >
                    {m}
                  </button>
                ))}
              </div>
            </div>
            <div>
              <button type="submit" className="btn btn-primary" disabled={running || !datasetId}>
                <Play size={14} /> {running ? "Running..." : "Execute Evaluation"}
              </button>
            </div>
          </div>
        </form>
      </div>

      {loading ? (
        <LoadingCard label="Loading evaluation runs..." />
      ) : runs.length === 0 ? (
        <EmptyState
          title="No evaluation runs yet"
          detail="Click a Quick Sample Evaluation above or create a dataset to compare accuracy, latency, and cost."
        />
      ) : (
        <div className="card">
          <h2 className="card-title">Evaluation History &amp; Model Comparison (click row to inspect outputs)</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Status</th>
                  <th>Model / Version</th>
                  <th>Accuracy</th>
                  <th>Avg Latency</th>
                  <th>Cost</th>
                  <th>Inspect</th>
                </tr>
              </thead>
              <tbody>
                {runs.flatMap((run) =>
                  Object.entries(run.summary).map(([label, stats]) => (
                    <tr
                      key={`${run.id}-${label}`}
                      onClick={() => void openRunDetail(run.id)}
                      style={{
                        cursor: "pointer",
                        background: selectedRun?.id === run.id ? "var(--surface-muted)" : undefined,
                      }}
                    >
                      <td style={{ fontWeight: 600 }}>{run.name}</td>
                      <td>
                        <StatusBadge status={run.status} />
                      </td>
                      <td className="mono">{label}</td>
                      <td className="mono">
                        {(stats.accuracy * 100).toFixed(1)}% ({stats.passed}/{stats.total})
                      </td>
                      <td className="mono">{stats.avg_latency_ms} ms</td>
                      <td className="mono">{formatInr(stats.total_cost_inr)}</td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={(e) => {
                            e.stopPropagation();
                            void openRunDetail(run.id);
                          }}
                        >
                          <Eye size={13} /> Outputs
                        </button>
                      </td>
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {selectedRun && (
        <div className="card">
          <div className="card-title">
            <span>Run Item Outputs — {selectedRun.name}</span>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSelectedRun(null)}>
              Close
            </button>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>Model</th>
                  <th>Result</th>
                  <th>Expected</th>
                  <th>Actual Model Output</th>
                  <th>Latency</th>
                  <th>Error</th>
                </tr>
              </thead>
              <tbody>
                {selectedRun.results.map((item) => (
                  <tr key={item.id}>
                    <td className="mono">{item.item_index + 1}</td>
                    <td className="mono">
                      {item.model}
                      {item.prompt_version ? `@v${item.prompt_version}` : ""}
                    </td>
                    <td>
                      <StatusBadge status={item.passed ? "succeeded" : "failed"} />
                    </td>
                    <td className="mono">{item.expected_text || "non-empty"}</td>
                    <td style={{ maxWidth: 380, whiteSpace: "pre-wrap", fontSize: 12 }}>
                      {item.output_text || "—"}
                    </td>
                    <td className="mono">{item.latency_ms} ms</td>
                    <td className="mono" style={{ color: "var(--danger)", fontSize: 12 }}>
                      {item.error || "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}

import { useEffect, useState, type FormEvent } from "react";
import { Play, Plus } from "lucide-react";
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

export function EvaluationsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Create dataset
  const [dsName, setDsName] = useState("Refund Policy QA");
  const [dsItemsJson, setDsItemsJson] = useState(
    JSON.stringify(
      [
        { input: "Order cold on arrival within 1 hour. Refund?", expected: "refund" },
        { input: "Order delivered 45 days ago. Refund?", expected: "ineligible" },
      ],
      null,
      2,
    ),
  );

  // Run eval
  const [runName, setRunName] = useState("Baseline Model Comparison");
  const [datasetId, setDatasetId] = useState("");
  const [modelsText, setModelsText] = useState("auto");

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [ds, r] = await Promise.all([
        apiRequest<Dataset[]>("/admin/v1/evaluations/datasets"),
        apiRequest<EvalRun[]>("/admin/v1/evaluations/runs"),
      ]);
      setDatasets(ds);
      setRuns(r);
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

  const createDataset = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const items = JSON.parse(dsItemsJson);
      const res = await apiRequest<{ id: string }>("/admin/v1/evaluations/datasets", {
        method: "POST",
        body: JSON.stringify({ name: dsName.trim(), items }),
      });
      setDatasetId(res.id);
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
    try {
      await apiRequest("/admin/v1/evaluations/runs", {
        method: "POST",
        body: JSON.stringify({
          dataset_id: datasetId,
          name: runName.trim(),
          models: modelsText
            .split(",")
            .map((m) => m.trim())
            .filter(Boolean),
        }),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Evaluation run failed.");
    } finally {
      setRunning(false);
    }
  };

  return (
    <>
      <PageHeader
        title="Evaluations"
        subtitle="Create golden datasets and compare models and prompt versions on accuracy, latency, and INR cost."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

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
            <label htmlFor="ds-items">Items JSON (input, expected)</label>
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
            <div className="field">
              <label htmlFor="run-models">Models (comma-separated)</label>
              <input
                id="run-models"
                className="input mono"
                value={modelsText}
                onChange={(e) => setModelsText(e.target.value)}
                required
              />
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
          detail="Create a dataset and execute an evaluation to compare model accuracy, latency, and cost."
        />
      ) : (
        <div className="card">
          <h2 className="card-title">Evaluation History & Model Comparison</h2>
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
                </tr>
              </thead>
              <tbody>
                {runs.flatMap((run) =>
                  Object.entries(run.summary).map(([label, stats]) => (
                    <tr key={`${run.id}-${label}`}>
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
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}

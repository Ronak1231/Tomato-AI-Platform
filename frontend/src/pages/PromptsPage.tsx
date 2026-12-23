import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Plus } from "lucide-react";
import { apiRequest } from "../api/client";
import {
  EmptyState,
  ErrorBanner,
  LoadingCard,
  PageHeader,
  formatTime,
} from "../components/UiPrimitives";

interface PromptSummary {
  id: string;
  name: string;
  slug: string;
  description: string;
  published_version: number | null;
  version_count: number;
  updated_at: string;
}

interface PromptVersion {
  id: string;
  version: number;
  template: string;
  system_prompt: string | null;
  variables: string[];
  model: string | null;
  created_at: string;
}

interface PromptDetail extends PromptSummary {
  versions: PromptVersion[];
}

export function PromptsPage() {
  const [prompts, setPrompts] = useState<PromptSummary[]>([]);
  const [selected, setSelected] = useState<PromptDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Create new prompt
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [template, setTemplate] = useState("Resolve customer request for {{order_id}}: {{issue}}");

  // New version
  const [verSystem, setVerSystem] = useState("");
  const [verTemplate, setVerTemplate] = useState("");

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await apiRequest<PromptSummary[]>("/admin/v1/prompts");
      setPrompts(list);
      if (list.length > 0 && !selected) {
        await openPrompt(list[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load prompts.");
    } finally {
      setLoading(false);
    }
  };

  const openPrompt = async (id: string) => {
    try {
      const detail = await apiRequest<PromptDetail>(`/admin/v1/prompts/${id}`);
      setSelected(detail);
      if (detail.versions.length > 0) {
        setVerSystem(detail.versions[0].system_prompt || "");
        setVerTemplate(detail.versions[0].template);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load prompt versions.");
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const res = await apiRequest<{ id: string }>("/admin/v1/prompts", {
        method: "POST",
        body: JSON.stringify({
          name: name.trim(),
          slug: slug.trim().toLowerCase(),
          system_prompt: systemPrompt.trim() || null,
          template,
          publish: true,
        }),
      });
      setName("");
      setSlug("");
      await load();
      await openPrompt(res.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create prompt.");
    }
  };

  const handleAddVersion = async (e: FormEvent) => {
    e.preventDefault();
    if (!selected) return;
    setError(null);
    try {
      await apiRequest(`/admin/v1/prompts/${selected.id}/versions`, {
        method: "POST",
        body: JSON.stringify({
          system_prompt: verSystem.trim() || null,
          template: verTemplate,
          publish: false,
        }),
      });
      await load();
      await openPrompt(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create version.");
    }
  };

  const handlePublish = async (version: number) => {
    if (!selected) return;
    setError(null);
    try {
      await apiRequest(`/admin/v1/prompts/${selected.id}/publish`, {
        method: "POST",
        body: JSON.stringify({ version }),
      });
      await load();
      await openPrompt(selected.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to publish version.");
    }
  };

  return (
    <>
      <PageHeader
        title="Prompt Registry"
        subtitle="Versioned prompt templates with {{variable}} extraction, zero-downtime promotion, and instant rollback."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      <form className="card" onSubmit={handleCreate}>
        <h2 className="card-title">Register New Prompt</h2>
        <div className="form-grid">
          <div className="field">
            <label htmlFor="p-name">Prompt Name</label>
            <input
              id="p-name"
              className="input"
              placeholder="Refund Classifier"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                if (!slug) {
                  setSlug(
                    e.target.value
                      .toLowerCase()
                      .replace(/[^a-z0-9]+/g, "-")
                      .replace(/^-|-$/g, ""),
                  );
                }
              }}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="p-slug">Slug</label>
            <input
              id="p-slug"
              className="input mono"
              placeholder="refund-classifier"
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
              required
            />
          </div>
          <div className="field" style={{ gridColumn: "1 / -1" }}>
            <label htmlFor="p-sys">System Prompt (optional)</label>
            <input
              id="p-sys"
              className="input"
              placeholder="You are a concise refund policy specialist."
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
            />
          </div>
          <div className="field" style={{ gridColumn: "1 / -1" }}>
            <label htmlFor="p-tpl">User Template</label>
            <textarea
              id="p-tpl"
              className="textarea"
              value={template}
              onChange={(e) => setTemplate(e.target.value)}
              required
            />
          </div>
        </div>
        <div style={{ marginTop: 12 }}>
          <button type="submit" className="btn btn-primary">
            <Plus size={14} /> Create & Publish v1
          </button>
        </div>
      </form>

      {loading ? (
        <LoadingCard label="Loading prompts..." />
      ) : prompts.length === 0 ? (
        <EmptyState title="No prompts yet" detail="Create your first versioned prompt above." />
      ) : (
        <div className="grid-2">
          <div className="card">
            <h2 className="card-title">Prompts ({prompts.length})</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Prompt</th>
                    <th>Published</th>
                    <th>Versions</th>
                  </tr>
                </thead>
                <tbody>
                  {prompts.map((p) => (
                    <tr
                      key={p.id}
                      onClick={() => void openPrompt(p.id)}
                      style={{
                        cursor: "pointer",
                        background: selected?.id === p.id ? "var(--surface-muted)" : undefined,
                      }}
                    >
                      <td>
                        <div style={{ fontWeight: 600 }}>{p.name}</div>
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          {p.slug}
                        </div>
                      </td>
                      <td>
                        {p.published_version ? (
                          <span className="badge badge-success">v{p.published_version}</span>
                        ) : (
                          <span className="badge badge-neutral">draft</span>
                        )}
                      </td>
                      <td className="mono">{p.version_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {selected && (
            <div className="card" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <h2 className="card-title">
                <span>{selected.name}</span>
                <span className="badge badge-info">
                  Active: {selected.published_version ? `v${selected.published_version}` : "None"}
                </span>
              </h2>

              <form onSubmit={handleAddVersion} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div className="field">
                  <label>New Version System Prompt</label>
                  <input
                    className="input"
                    value={verSystem}
                    onChange={(e) => setVerSystem(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>New Version Template</label>
                  <textarea
                    className="textarea"
                    value={verTemplate}
                    onChange={(e) => setVerTemplate(e.target.value)}
                    required
                  />
                </div>
                <div>
                  <button type="submit" className="btn btn-secondary btn-sm">
                    Save as New Draft Version
                  </button>
                </div>
              </form>

              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {selected.versions.map((v) => {
                  const isLive = selected.published_version === v.version;
                  return (
                    <div
                      key={v.id}
                      style={{
                        border: "1px solid var(--border)",
                        borderRadius: "var(--radius)",
                        padding: 12,
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          marginBottom: 6,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <strong>v{v.version}</strong>
                          {isLive && <span className="badge badge-success">Published</span>}
                          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                            {formatTime(v.created_at)}
                          </span>
                        </div>
                        {!isLive && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => void handlePublish(v.version)}
                          >
                            <CheckCircle2 size={13} />{" "}
                            {selected.published_version && v.version < selected.published_version
                              ? "Rollback"
                              : "Publish"}
                          </button>
                        )}
                      </div>
                      <pre className="code-block" style={{ fontSize: 11 }}>
                        {v.template}
                      </pre>
                      {v.variables.length > 0 && (
                        <div style={{ marginTop: 6, fontSize: 11, color: "var(--text-muted)" }}>
                          Variables: {v.variables.map((x) => `{{${x}}}`).join(", ")}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </>
  );
}

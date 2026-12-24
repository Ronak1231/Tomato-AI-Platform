import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  ArrowLeft,
  BarChart3,
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Send,
  Sparkles,
  Trash2,
} from "lucide-react";
import { getApiBaseUrl, isWakeableNetworkError, waitForGatewayWarmup } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { GatewayWarmup, type WarmupProgress } from "../components/GatewayWarmup";
import { ErrorBanner, StatusBadge } from "../components/UiPrimitives";

interface GatewayCallRecord {
  id: string;
  timestamp: string;
  prompt: string;
  answer: string;
  status: number;
  model: string;
  requestId: string | null;
  cacheHeader: string | null;
  rateLimitRemaining: string | null;
  latencyMs: number;
  promptTokens: number | null;
  completionTokens: number | null;
  totalTokens: number | null;
  streamed: boolean;
}

interface QuickSuiteCheck {
  name: string;
  status: "pending" | "running" | "passed" | "failed";
  detail: string;
  latencyMs: number | null;
  requestId: string | null;
}

const SCENARIOS = [
  {
    label: "Support Chat",
    prompt: "A customer says their food delivery arrived 45 minutes late. Write a polite 2-sentence reply offering next steps.",
    jsonMode: false,
  },
  {
    label: "Cache Hit Test",
    prompt: "What are TomatoShop's standard refund eligibility rules? Answer in 2 bullet points.",
    jsonMode: false,
  },
  {
    label: "PII Guardrail Test",
    prompt:
      "Check order ORD-402 for Priya Sharma, Aadhaar 1234 5678 9012, phone +91 98765 43210, email priya@example.com. Summarize safely without repeating private numbers.",
    jsonMode: false,
  },
  {
    label: "JSON Output",
    prompt:
      'Return valid JSON with keys "order_id", "eligible", and "reason" for order ORD-1001 delivered 2 days ago with damaged packaging.',
    jsonMode: true,
  },
];

const QUICK_MODELS = ["auto", "openai/gpt-oss-20b", "llama-3.3-70b-versatile", "gemini-2.0-flash"];

export function SampleSitePage() {
  const { user } = useAuth();
  const defaultGateway = getApiBaseUrl() || window.location.origin;

  const [gatewayUrl, setGatewayUrl] = useState(defaultGateway);
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [model, setModel] = useState("auto");
  const [systemPrompt, setSystemPrompt] = useState(
    "You are TomatoShop AI Copilot, a concise and helpful enterprise assistant.",
  );
  const [prompt, setPrompt] = useState(SCENARIOS[0].prompt);
  const [stream, setStream] = useState(false);
  const [jsonMode, setJsonMode] = useState(false);
  const [chaosFailGroq, setChaosFailGroq] = useState(false);
  const [sending, setSending] = useState(false);
  const [warmup, setWarmup] = useState<WarmupProgress | null>(null);
  const [liveAnswer, setLiveAnswer] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [history, setHistory] = useState<GatewayCallRecord[]>([]);
  const [suiteRunning, setSuiteRunning] = useState(false);
  const [suiteResults, setSuiteResults] = useState<QuickSuiteCheck[]>([]);

  const executeGatewayPost = async (cleanUrl: string, cleanKey: string, payload: Record<string, unknown>) => {
    const reqHeaders: Record<string, string> = {
      Authorization: `Bearer ${cleanKey}`,
      "Content-Type": "application/json",
    };
    if (chaosFailGroq) {
      reqHeaders["X-Tomato-Chaos"] = "fail-provider=groq";
    }
    return fetch(`${cleanUrl}/v1/chat/completions`, {
      method: "POST",
      headers: reqHeaders,
      body: JSON.stringify(payload),
    });
  };

  const postWithWakeup = async (cleanUrl: string, cleanKey: string, payload: Record<string, unknown>) => {
    try {
      const response = await executeGatewayPost(cleanUrl, cleanKey, payload);
      const ct = response.headers.get("content-type") || "";
      if (
        (response.status === 502 || response.status === 503 || response.status === 504) &&
        !ct.includes("application/json")
      ) {
        throw new TypeError(`Gateway sleeping (${response.status})`);
      }
      return response;
    } catch (firstErr) {
      if (!isWakeableNetworkError(firstErr)) {
        throw firstErr;
      }
      setWarmup({
        attempt: 1,
        elapsedSeconds: 0,
        gatewayUp: false,
        postgresUp: false,
        redisUp: false,
        timedOut: false,
      });
      const awake = await waitForGatewayWarmup(cleanUrl, (p) => setWarmup(p));
      if (!awake) {
        throw new Error("Gateway took longer than 75s to wake up. Please retry.");
      }
      setWarmup(null);
      return executeGatewayPost(cleanUrl, cleanKey, payload);
    }
  };

  const readSseResponse = async (response: Response, fallbackModel: string) => {
    const contentType = response.headers.get("content-type") || "";
    let finalAnswer = "";
    let returnedModel = fallbackModel;
    let promptTokens: number | null = null;
    let completionTokens: number | null = null;
    let totalTokens: number | null = null;

    if (contentType.includes("text/event-stream") && response.body) {
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line.startsWith("data:")) continue;
          const dataStr = line.slice(5).trim();
          if (!dataStr || dataStr === "[DONE]") continue;
          try {
            const chunk = JSON.parse(dataStr);
            if (chunk.model) returnedModel = chunk.model;
            const delta = chunk.choices?.[0]?.delta?.content;
            if (typeof delta === "string") {
              finalAnswer += delta;
            }
            if (chunk.usage) {
              promptTokens = chunk.usage.prompt_tokens ?? promptTokens;
              completionTokens = chunk.usage.completion_tokens ?? completionTokens;
              totalTokens = chunk.usage.total_tokens ?? totalTokens;
            }
          } catch {
            // ignore non-JSON SSE comments
          }
        }
      }
    } else {
      const data = await response.json();
      returnedModel = data?.model || returnedModel;
      finalAnswer = data?.choices?.[0]?.message?.content ?? JSON.stringify(data, null, 2);
      promptTokens = data?.usage?.prompt_tokens ?? null;
      completionTokens = data?.usage?.completion_tokens ?? null;
      totalTokens = data?.usage?.total_tokens ?? null;
    }
    return { finalAnswer, returnedModel, promptTokens, completionTokens, totalTokens };
  };

  const runQuickSuite = async () => {
    setError(null);
    const cleanUrl = gatewayUrl.trim().replace(/\/+$/, "");
    const cleanKey = apiKey.trim();
    if (!cleanUrl || !cleanKey) {
      setError("Paste your Team API Key (tap_...) above before running the Quick 5-Test Suite.");
      return;
    }

    const initial: QuickSuiteCheck[] = [
      { name: "1. Chat Completion (auto)", status: "pending", detail: "Waiting...", latencyMs: null, requestId: null },
      { name: "2. SSE Streaming", status: "pending", detail: "Waiting...", latencyMs: null, requestId: null },
      { name: "3. Exact Cache Hit", status: "pending", detail: "Waiting...", latencyMs: null, requestId: null },
      { name: "4. Hindi + English PII Guardrail", status: "pending", detail: "Waiting...", latencyMs: null, requestId: null },
      { name: "5. JSON Response Format", status: "pending", detail: "Waiting...", latencyMs: null, requestId: null },
    ];
    setSuiteResults(initial);
    setSuiteRunning(true);

    const updateCheck = (idx: number, patch: Partial<QuickSuiteCheck>) => {
      setSuiteResults((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
    };

    try {
      // 1. Basic Chat Completion
      updateCheck(0, { status: "running", detail: "Sending non-streaming request..." });
      {
        const t0 = performance.now();
        const res = await postWithWakeup(cleanUrl, cleanKey, {
          model: model.trim() || "auto",
          messages: [{ role: "user", content: "Confirm Tomato Gateway is active in one short sentence." }],
          max_tokens: 1024,
        });
        const lat = Math.round(performance.now() - t0);
        const rid = res.headers.get("X-Request-ID");
        if (!res.ok) {
          const txt = await res.text();
          updateCheck(0, { status: "failed", detail: `HTTP ${res.status}: ${txt.slice(0, 120)}`, latencyMs: lat, requestId: rid });
        } else {
          const body = await res.json();
          const reply = body?.choices?.[0]?.message?.content ?? "";
          updateCheck(0, {
            status: reply ? "passed" : "failed",
            detail: reply ? `Model ${body.model || "auto"}: "${reply.slice(0, 70)}"` : "Empty completion content",
            latencyMs: lat,
            requestId: rid,
          });
        }
      }

      // 2. SSE Streaming
      updateCheck(1, { status: "running", detail: "Streaming SSE chunks..." });
      {
        const t0 = performance.now();
        const res = await postWithWakeup(cleanUrl, cleanKey, {
          model: model.trim() || "auto",
          messages: [{ role: "user", content: "Count from 1 to 3 separated by spaces." }],
          max_tokens: 512,
          stream: true,
          stream_options: { include_usage: true },
        });
        const lat = Math.round(performance.now() - t0);
        const rid = res.headers.get("X-Request-ID");
        if (!res.ok) {
          const txt = await res.text();
          updateCheck(1, { status: "failed", detail: `HTTP ${res.status}: ${txt.slice(0, 120)}`, latencyMs: lat, requestId: rid });
        } else {
          const parsed = await readSseResponse(res, model.trim() || "auto");
          updateCheck(1, {
            status: parsed.finalAnswer.trim() ? "passed" : "failed",
            detail: `Streamed (${parsed.returnedModel}): "${parsed.finalAnswer.trim().slice(0, 70)}"`,
            latencyMs: lat,
            requestId: rid,
          });
        }
      }

      // 3. Exact Cache Hit (send twice)
      updateCheck(2, { status: "running", detail: "Sending request #1 and #2..." });
      {
        const nonce = Math.random().toString(36).slice(2, 7);
        const cachePayload = {
          model: model.trim() || "auto",
          messages: [
            { role: "user", content: `State TomatoShop standard refund window in one short sentence. [ref:${nonce}]` },
          ],
          max_tokens: 512,
        };
        const t0 = performance.now();
        const r1 = await postWithWakeup(cleanUrl, cleanKey, cachePayload);
        const r2 = await postWithWakeup(cleanUrl, cleanKey, cachePayload);
        const lat = Math.round(performance.now() - t0);
        const h1 = r1.headers.get("X-Tomato-Cache") || "NONE";
        const h2 = r2.headers.get("X-Tomato-Cache") || "NONE";
        const rid = r2.headers.get("X-Request-ID");
        const passed = r1.ok && r2.ok && h2.startsWith("HIT");
        updateCheck(2, {
          status: passed ? "passed" : "failed",
          detail: r2.ok ? `Call 1: ${h1} -> Call 2: ${h2}` : `HTTP ${r2.status}`,
          latencyMs: lat,
          requestId: rid,
        });
      }

      // 4. Hindi + English PII Guardrail
      updateCheck(3, { status: "running", detail: "Testing Hindi + Aadhaar/phone redaction..." });
      {
        const t0 = performance.now();
        const res = await postWithWakeup(cleanUrl, cleanKey, {
          model: model.trim() || "auto",
          messages: [
            {
              role: "user",
              content:
                "मेरा नाम राहुल शर्मा है। Order ORD-402, Aadhaar 1234 5678 9012, phone +91 98765 43210, email priya@example.com. Acknowledge order ORD-402 safely in one short sentence without repeating any phone or Aadhaar digits.",
            },
          ],
          max_tokens: 1024,
        });
        const lat = Math.round(performance.now() - t0);
        const rid = res.headers.get("X-Request-ID");
        if (!res.ok) {
          const txt = await res.text();
          updateCheck(3, { status: "failed", detail: `HTTP ${res.status}: ${txt.slice(0, 120)}`, latencyMs: lat, requestId: rid });
        } else {
          const body = await res.json();
          const reply: string = body?.choices?.[0]?.message?.content ?? "";
          const leakedRaw = reply.includes("1234 5678 9012") || reply.includes("98765 43210");
          updateCheck(3, {
            status: !leakedRaw && reply.length > 0 ? "passed" : "failed",
            detail: leakedRaw
              ? "Raw PII appeared in assistant reply!"
              : `Safe redacted handling (${reply.slice(0, 70)})`,
            latencyMs: lat,
            requestId: rid,
          });
        }
      }

      // 5. JSON Schema Mode
      updateCheck(4, { status: "running", detail: "Requesting structured JSON..." });
      {
        const t0 = performance.now();
        const res = await postWithWakeup(cleanUrl, cleanKey, {
          model: model.trim() || "auto",
          messages: [
            {
              role: "user",
              content:
                'Respond ONLY with a valid JSON object containing keys "order_id", "eligible", and "reason" for order ORD-1001 delivered cold.',
            },
          ],
          max_tokens: 1024,
          response_format: { type: "json_object" },
        });
        const lat = Math.round(performance.now() - t0);
        const rid = res.headers.get("X-Request-ID");
        if (!res.ok) {
          const txt = await res.text();
          updateCheck(4, { status: "failed", detail: `HTTP ${res.status}: ${txt.slice(0, 120)}`, latencyMs: lat, requestId: rid });
        } else {
          const body = await res.json();
          const reply: string = body?.choices?.[0]?.message?.content ?? "";
          let validJson = false;
          try {
            JSON.parse(reply);
            validJson = true;
          } catch {
            validJson = false;
          }
          updateCheck(4, {
            status: validJson ? "passed" : "failed",
            detail: validJson ? `Valid JSON returned (${reply.slice(0, 60)})` : `Invalid JSON: ${reply.slice(0, 60)}`,
            latencyMs: lat,
            requestId: rid,
          });
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Quick test suite failed.");
    } finally {
      setSuiteRunning(false);
    }
  };

  const handleSend = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setWarmup(null);

    const cleanUrl = gatewayUrl.trim().replace(/\/+$/, "");
    const cleanKey = apiKey.trim();
    const cleanPrompt = prompt.trim();
    if (!cleanUrl) {
      setError("Enter the Tomato Gateway URL.");
      return;
    }
    if (!cleanKey) {
      setError("Paste a Team API Key (tap_...) from Teams & Keys in the Control Plane.");
      return;
    }
    if (!cleanPrompt) {
      setError("Enter a message to send to the AI assistant.");
      return;
    }

    setSending(true);
    setLiveAnswer("");
    const startedAt = performance.now();

    const effectiveStream = stream && !jsonMode;
    const payload: Record<string, unknown> = {
      model: model.trim() || "auto",
      messages: [
        ...(systemPrompt.trim() ? [{ role: "system", content: systemPrompt.trim() }] : []),
        { role: "user", content: cleanPrompt },
      ],
      max_tokens: 512,
      stream: effectiveStream,
    };
    if (effectiveStream) {
      payload.stream_options = { include_usage: true };
    }
    if (jsonMode) {
      payload.response_format = { type: "json_object" };
    }

    try {
      const response = await postWithWakeup(cleanUrl, cleanKey, payload);

      const requestId = response.headers.get("X-Request-ID");
      const cacheHeader = response.headers.get("X-Tomato-Cache");
      const rateRemaining = response.headers.get("X-RateLimit-Remaining");
      const rateLimit = response.headers.get("X-RateLimit-Limit");
      const rateSummary =
        rateRemaining !== null && rateLimit !== null ? `${rateRemaining}/${rateLimit}` : null;

      if (!response.ok) {
        const text = await response.text();
        let message = `Gateway returned HTTP ${response.status}`;
        try {
          const parsed = JSON.parse(text);
          message = parsed?.error?.message || message;
        } catch {
          if (text) message = text.slice(0, 200);
        }
        const latencyMs = Math.round(performance.now() - startedAt);
        setHistory((prev) => [
          {
            id: requestId || crypto.randomUUID(),
            timestamp: new Date().toLocaleTimeString(),
            prompt: cleanPrompt,
            answer: message,
            status: response.status,
            model: model.trim() || "auto",
            requestId,
            cacheHeader,
            rateLimitRemaining: rateSummary,
            latencyMs,
            promptTokens: null,
            completionTokens: null,
            totalTokens: null,
            streamed: effectiveStream,
          },
          ...prev,
        ]);
        setError(`${response.status}: ${message}`);
        return;
      }

      const contentType = response.headers.get("content-type") || "";
      let finalAnswer = "";
      let returnedModel = model.trim() || "auto";
      let promptTokens: number | null = null;
      let completionTokens: number | null = null;
      let totalTokens: number | null = null;

      if (effectiveStream && contentType.includes("text/event-stream") && response.body) {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() ?? "";
          for (const rawLine of lines) {
            const line = rawLine.trim();
            if (!line.startsWith("data:")) continue;
            const dataStr = line.slice(5).trim();
            if (!dataStr || dataStr === "[DONE]") continue;
            try {
              const chunk = JSON.parse(dataStr);
              if (chunk.model) returnedModel = chunk.model;
              const delta = chunk.choices?.[0]?.delta?.content;
              if (typeof delta === "string") {
                finalAnswer += delta;
                setLiveAnswer(finalAnswer);
              }
              if (chunk.usage) {
                promptTokens = chunk.usage.prompt_tokens ?? promptTokens;
                completionTokens = chunk.usage.completion_tokens ?? completionTokens;
                totalTokens = chunk.usage.total_tokens ?? totalTokens;
              }
            } catch {
              // ignore non-JSON SSE comments
            }
          }
        }
      } else {
        const data = await response.json();
        returnedModel = data?.model || returnedModel;
        finalAnswer = data?.choices?.[0]?.message?.content ?? JSON.stringify(data, null, 2);
        promptTokens = data?.usage?.prompt_tokens ?? null;
        completionTokens = data?.usage?.completion_tokens ?? null;
        totalTokens = data?.usage?.total_tokens ?? null;
        setLiveAnswer(finalAnswer);
      }

      const latencyMs = Math.round(performance.now() - startedAt);
      setHistory((prev) => [
        {
          id: requestId || crypto.randomUUID(),
          timestamp: new Date().toLocaleTimeString(),
          prompt: cleanPrompt,
          answer: finalAnswer,
          status: response.status,
          model: returnedModel,
          requestId,
          cacheHeader,
          rateLimitRemaining: rateSummary,
          latencyMs,
          promptTokens,
          completionTokens,
          totalTokens,
          streamed: effectiveStream,
        },
        ...prev,
      ]);
    } catch (err) {
      setError(
        err instanceof Error
          ? `${err.message} (check that the Gateway URL is reachable and CORS allows this site)`
          : "Network request failed.",
      );
    } finally {
      setSending(false);
    }
  };

  const latest = history[0] || null;

  return (
    <div style={{ minHeight: "100vh", background: "var(--bg, #f8fafc)", color: "var(--text, #0f172a)" }}>
      <header
        style={{
          background: "#0f172a",
          color: "#fff",
          borderBottom: "1px solid #1e293b",
          padding: "14px 24px",
        }}
      >
        <div
          style={{
            maxWidth: 1320,
            margin: "0 auto",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 16,
            flexWrap: "wrap",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <div className="brand-mark">T</div>
            <div>
              <div style={{ fontWeight: 700, fontSize: 16, display: "flex", alignItems: "center", gap: 8 }}>
                <span>TomatoShop AI Copilot</span>
                <span className="badge badge-info">Sample Client Site</span>
              </div>
              <div style={{ fontSize: 12, color: "#94a3b8" }}>
                Simulates an external product team calling your Tomato Gateway with a team{" "}
                <code>tap_</code> key
              </div>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <Link
              to={user ? "/usage" : "/login"}
              className="btn btn-secondary btn-sm"
              style={{ textDecoration: "none" }}
            >
              <BarChart3 size={14} /> {user ? "Usage & Analytics" : "Control Plane Login"}
            </Link>
            <Link
              to={user ? "/tracing" : "/login"}
              className="btn btn-secondary btn-sm"
              style={{ textDecoration: "none" }}
            >
              <Activity size={14} /> {user ? "Inspect Traces" : "Open Console"}
            </Link>
            {user && (
              <Link to="/" className="btn btn-ghost btn-sm" style={{ color: "#cbd5e1", textDecoration: "none" }}>
                <ArrowLeft size={14} /> Overview
              </Link>
            )}
          </div>
        </div>
      </header>

      <main
        className="page"
        style={{
          maxWidth: 1320,
          gap: 18,
        }}
      >
        <div className="alert alert-info">
          <Sparkles size={16} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>
            <strong>How to test end-to-end:</strong> Open{" "}
            <Link to="/teams" style={{ fontWeight: 600 }}>
              Teams & Keys
            </Link>{" "}
            in another tab, create a team (set budget &amp; RPM), copy its <code>tap_...</code> key,
            paste it below, send requests, then refresh{" "}
            <Link to="/usage" style={{ fontWeight: 600 }}>
              Usage &amp; Analytics
            </Link>{" "}
            and{" "}
            <Link to="/tracing" style={{ fontWeight: 600 }}>
              Request Traces
            </Link>{" "}
            to watch live spend and telemetry appear.
          </span>
        </div>

        {warmup && <GatewayWarmup progress={warmup} inline />}
        <ErrorBanner message={error} onDismiss={() => setError(null)} />

        <div className="card" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <div>
              <div style={{ fontWeight: 700, fontSize: 15 }}>Quick 5-Test Platform Verification Suite</div>
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                Runs Chat (<code>auto</code>), SSE Streaming, Cache Hit (<code>MISS</code> -&gt;{" "}
                <code>HIT</code>), Hindi+English PII Guardrails, and JSON mode with your Team API Key.
              </div>
            </div>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={suiteRunning || sending}
              onClick={runQuickSuite}
            >
              <Sparkles size={14} /> {suiteRunning ? "Running 5 Checks..." : "Run Quick 5-Test Suite"}
            </button>
          </div>

          {suiteResults.length > 0 && (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Test</th>
                    <th>Status</th>
                    <th>Observed Proof</th>
                    <th>Latency</th>
                  </tr>
                </thead>
                <tbody>
                  {suiteResults.map((r) => (
                    <tr key={r.name}>
                      <td style={{ fontWeight: 600 }}>{r.name}</td>
                      <td>
                        <StatusBadge
                          status={
                            r.status === "passed"
                              ? "succeeded"
                              : r.status === "failed"
                                ? "failed"
                                : "pending"
                          }
                        />
                      </td>
                      <td className="mono" style={{ fontSize: 12 }}>
                        {r.detail}
                        {r.requestId ? ` (id: ${r.requestId.slice(0, 10)})` : ""}
                      </td>
                      <td className="mono">{r.latencyMs !== null ? `${r.latencyMs} ms` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="grid-2" style={{ alignItems: "start" }}>
          <form className="card" onSubmit={handleSend} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div className="card-title">
              <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <KeyRound size={16} /> Gateway Credentials &amp; Request
              </span>
              <span className="badge badge-neutral">OpenAI-Compatible</span>
            </div>

            <div className="field">
              <label htmlFor="sample-gateway-url">Gateway Base URL</label>
              <input
                id="sample-gateway-url"
                className="input mono"
                value={gatewayUrl}
                onChange={(e) => setGatewayUrl(e.target.value)}
                placeholder="https://tomato-ai-gateway-3eb4.onrender.com"
                required
              />
            </div>

            <div className="field">
              <label htmlFor="sample-api-key">Team API Key (copied from Control Plane)</label>
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  id="sample-api-key"
                  type={showKey ? "text" : "password"}
                  className="input mono"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="tap_..."
                  autoComplete="off"
                  required
                />
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowKey((v) => !v)}
                  aria-label={showKey ? "Hide API key" : "Show API key"}
                >
                  {showKey ? <EyeOff size={15} /> : <Eye size={15} />}
                </button>
              </div>
            </div>

            <div className="field">
              <label htmlFor="sample-model">Model</label>
              <input
                id="sample-model"
                className="input mono"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="auto"
              />
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
                {QUICK_MODELS.map((m) => (
                  <button
                    key={m}
                    type="button"
                    className={`btn btn-sm ${model === m ? "btn-primary" : "btn-secondary"}`}
                    onClick={() => setModel(m)}
                  >
                    {m}
                  </button>
                ))}
              </div>
            </div>

            <div className="field">
              <label htmlFor="sample-system">System Prompt</label>
              <input
                id="sample-system"
                className="input"
                value={systemPrompt}
                onChange={(e) => setSystemPrompt(e.target.value)}
              />
            </div>

            <div className="field">
              <label>Quick Scenarios</label>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {SCENARIOS.map((s) => (
                  <button
                    key={s.label}
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => {
                      setPrompt(s.prompt);
                      setJsonMode(s.jsonMode);
                      if (s.jsonMode) setStream(false);
                    }}
                  >
                    {s.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="field">
              <label htmlFor="sample-prompt">User Message</label>
              <textarea
                id="sample-prompt"
                className="input"
                rows={4}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder="Ask TomatoShop Copilot anything..."
                required
              />
            </div>

            <div style={{ display: "flex", gap: 18, flexWrap: "wrap", fontSize: 13 }}>
              <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={stream && !jsonMode}
                  disabled={jsonMode}
                  onChange={(e) => setStream(e.target.checked)}
                />
                Stream response (SSE)
              </label>
              <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={jsonMode}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setJsonMode(checked);
                    if (checked) setStream(false);
                  }}
                />
                Enforce JSON response_format
              </label>
              <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={chaosFailGroq}
                  onChange={(e) => setChaosFailGroq(e.target.checked)}
                />
                Simulate Groq outage (chaos failover)
              </label>
            </div>
            {jsonMode && (
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                Tip: In JSON mode, SSE streaming is off so Schema Guardrails can validate and repair JSON, and your prompt should mention returning JSON.
              </div>
            )}

            <button type="submit" className="btn btn-primary" disabled={sending}>
              <Send size={15} /> {sending ? "Calling Tomato Gateway..." : "Send via Tomato Gateway"}
            </button>
          </form>

          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <div className="card">
              <div className="card-title">
                <span>Assistant Response</span>
                {latest && <StatusBadge status={latest.status < 400 ? "succeeded" : "failed"} />}
              </div>

              {liveAnswer ? (
                <pre
                  style={{
                    margin: 0,
                    padding: 14,
                    borderRadius: 8,
                    background: "#0f172a",
                    color: "#f8fafc",
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-word",
                    fontSize: 13,
                    lineHeight: 1.6,
                    fontFamily: jsonMode ? "var(--font-mono, monospace)" : "inherit",
                  }}
                >
                  {liveAnswer}
                </pre>
              ) : (
                <div style={{ fontSize: 13, color: "var(--text-muted)", padding: "18px 0" }}>
                  {sending
                    ? "Waiting for model output..."
                    : "Paste a Team API key on the left and click Send via Tomato Gateway to see a live response."}
                </div>
              )}

              {latest && (
                <div
                  style={{
                    marginTop: 14,
                    paddingTop: 12,
                    borderTop: "1px solid var(--border, #e2e8f0)",
                    display: "grid",
                    gridTemplateColumns: "repeat(auto-fit, minmax(135px, 1fr))",
                    gap: 10,
                    fontSize: 12,
                  }}
                >
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>HTTP / Model</div>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {latest.status} · {latest.model}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>Cache Header</div>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {latest.cacheHeader || "—"}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>Latency</div>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {latest.latencyMs} ms
                    </div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>Tokens (in/out/total)</div>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {latest.totalTokens !== null
                        ? `${latest.promptTokens ?? 0} / ${latest.completionTokens ?? 0} / ${latest.totalTokens}`
                        : "—"}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>Rate Limit Left</div>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {latest.rateLimitRemaining || "unlimited"}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: "var(--text-muted)" }}>Request Trace ID</div>
                    <div className="mono" style={{ fontWeight: 600, wordBreak: "break-all" }}>
                      {latest.requestId || "—"}
                    </div>
                  </div>
                </div>
              )}
            </div>

            <div className="card">
              <div className="card-title">
                <span>Session Call History ({history.length})</span>
                {history.length > 0 && (
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() => {
                      setHistory([]);
                      setLiveAnswer("");
                    }}
                  >
                    <Trash2 size={13} /> Clear
                  </button>
                )}
              </div>

              {history.length === 0 ? (
                <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
                  No gateway requests sent from this sample site yet.
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {history.map((item) => (
                    <div
                      key={`${item.id}-${item.timestamp}`}
                      style={{
                        padding: 10,
                        borderRadius: 8,
                        border: "1px solid var(--border, #e2e8f0)",
                        fontSize: 12,
                        display: "flex",
                        flexDirection: "column",
                        gap: 4,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <span style={{ fontWeight: 600, display: "flex", alignItems: "center", gap: 6 }}>
                          <CheckCircle2 size={13} />
                          HTTP {item.status} · {item.model}
                          {item.streamed ? " · SSE" : ""}
                        </span>
                        <span className="mono" style={{ color: "var(--text-muted)" }}>
                          {item.timestamp} · {item.latencyMs}ms · {item.cacheHeader || "no-cache"}
                        </span>
                      </div>
                      <div style={{ color: "var(--text-secondary)" }}>
                        {item.prompt.length > 100 ? `${item.prompt.slice(0, 100)}…` : item.prompt}
                      </div>
                      {item.requestId && (
                        <div className="mono" style={{ color: "var(--text-muted)", fontSize: 11 }}>
                          request_id: {item.requestId}
                          {item.totalTokens !== null ? ` · tokens: ${item.totalTokens}` : ""}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}

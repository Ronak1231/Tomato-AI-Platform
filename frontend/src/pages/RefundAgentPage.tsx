import { useEffect, useState, type FormEvent } from "react";
import { Play, RotateCcw } from "lucide-react";
import { apiRequest } from "../api/client";
import {
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
  formatInr,
} from "../components/UiPrimitives";

interface OrderRow {
  order_id: string;
  customer_name: string;
  customer_email: string;
  amount_inr: string;
  status: string;
  item_name: string;
  reason: string;
  resolution_note: string;
  days_since_delivery: number;
}

interface ResolveResult {
  order_id: string;
  final_answer: string;
  order_status: string | null;
  resolution_note: string | null;
  tool_calls: { step: number; tool: string; arguments: unknown; result: unknown }[];
  gateway_request_ids: string[];
  total_tokens: number;
}

const DEFAULT_CUSTOMER_MESSAGES: Record<string, string> = {
  "ORD-1001": "My pizza and garlic bread arrived cold and 55 minutes late. Please issue a refund.",
  "ORD-1002":
    "My Smart Espresso Machine Mini heating element stopped working on day 3. Please help resolve or refund ₹12,999.",
  "ORD-1003":
    "I changed my mind about the Ceramic Pour-Over Kit after 45 days. Can I still return it for a refund?",
  "ORD-1004":
    "My Cold Brew Pack arrived with 2 of 6 bottles missing from the sealed box. Please issue a partial refund for the missing bottles.",
  "ORD-1005":
    "I was charged twice on UPI during checkout for my Matcha Tasting Box. Please refund the duplicate ₹450 charge.",
  "ORD-1006":
    "Hi, just checking the delivery status and invoice details for my Stainless Milk Frother order.",
};

function defaultMessageForOrder(order: OrderRow): string {
  if (DEFAULT_CUSTOMER_MESSAGES[order.order_id]) {
    return DEFAULT_CUSTOMER_MESSAGES[order.order_id];
  }
  if (order.reason && order.reason.trim()) {
    return `Regarding ${order.item_name}: ${order.reason} Please help resolve this.`;
  }
  return `Hi, I have a question about my completed order ${order.order_id} (${order.item_name}).`;
}

export function RefundAgentPage() {
  const [orders, setOrders] = useState<OrderRow[]>([]);
  const [showAllOrders, setShowAllOrders] = useState(false);
  const [orderId, setOrderId] = useState("ORD-1001");
  const [message, setMessage] = useState(DEFAULT_CUSTOMER_MESSAGES["ORD-1001"]);
  const [apiKey, setApiKey] = useState("");
  const [model, setModel] = useState("auto");
  const [chaosProvider, setChaosProvider] = useState("");
  const [result, setResult] = useState<ResolveResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectOrder = (nextId: string, list: OrderRow[] = orders) => {
    setOrderId(nextId);
    const match = list.find((o) => o.order_id === nextId);
    if (match) {
      setMessage(defaultMessageForOrder(match));
    } else if (DEFAULT_CUSTOMER_MESSAGES[nextId]) {
      setMessage(DEFAULT_CUSTOMER_MESSAGES[nextId]);
    }
  };

  const loadOrders = async (syncMessage = false) => {
    setLoading(true);
    setError(null);
    try {
      const list = await apiRequest<OrderRow[]>("/admin/v1/refund-agent/orders");
      setOrders(list);
      if (syncMessage && list.length > 0) {
        const current = list.find((o) => o.order_id === orderId) || list[0];
        setOrderId(current.order_id);
        setMessage(defaultMessageForOrder(current));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load orders.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadOrders(true);
  }, []);

  const handleResolve = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!apiKey.trim().startsWith("tap_")) {
      setError("Enter a valid Team API Key (tap_...) from Teams & Keys to route through the gateway.");
      return;
    }
    setRunning(true);
    try {
      const res = await apiRequest<ResolveResult>("/admin/v1/refund-agent/resolve", {
        method: "POST",
        body: JSON.stringify({
          order_id: orderId,
          customer_message: message,
          team_api_key: apiKey.trim(),
          model: model.trim() || "auto",
          chaos_fail_provider: chaosProvider || null,
        }),
      });
      setResult(res);
      await loadOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refund agent run failed.");
    } finally {
      setRunning(false);
    }
  };

  const handleReset = async () => {
    setError(null);
    try {
      await apiRequest("/admin/v1/refund-agent/reset", { method: "POST" });
      setResult(null);
      await loadOrders(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reset failed.");
    }
  };

  const refundOrders = orders.filter((o) => o.status !== "delivered" || o.reason.trim() !== "");
  const selectableOrders = showAllOrders ? orders : refundOrders.length > 0 ? refundOrders : orders;
  const visibleTableOrders = showAllOrders ? orders : refundOrders.length > 0 ? refundOrders : orders;

  return (
    <>
      <PageHeader
        title="Reference Refund-Resolution Agent"
        subtitle="End-to-end demonstration: all LLM tool calls route exclusively through Tomato Gateway (/v1/chat/completions) with full tracing, budgets, and fallback."
        actions={
          <button type="button" className="btn btn-secondary" onClick={() => void handleReset()}>
            <RotateCcw size={14} /> Reset Seed Orders
          </button>
        }
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      <div className="grid-2">
        <form className="card" onSubmit={handleResolve} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <h2 className="card-title">Run Refund Resolution</h2>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="ra-order">Order</label>
              <select
                id="ra-order"
                className="select"
                value={orderId}
                onChange={(e) => selectOrder(e.target.value)}
              >
                {selectableOrders.map((o) => (
                  <option key={o.order_id} value={o.order_id}>
                    {o.order_id} — {o.item_name} ({formatInr(o.amount_inr)}) [{o.status}]
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="ra-model">Gateway Model</label>
              <input
                id="ra-model"
                className="input mono"
                value={model}
                onChange={(e) => setModel(e.target.value)}
              />
            </div>
          </div>

          <div className="form-grid">
            <div className="field">
              <label htmlFor="ra-key">Team API Key</label>
              <input
                id="ra-key"
                type="password"
                className="input mono"
                placeholder="tap_..."
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="ra-chaos">Simulate Chaos Failure (optional)</label>
              <select
                id="ra-chaos"
                className="select"
                value={chaosProvider}
                onChange={(e) => setChaosProvider(e.target.value)}
              >
                <option value="">None (normal routing)</option>
                <option value="openai">fail-provider=openai</option>
                <option value="groq">fail-provider=groq</option>
              </select>
            </div>
          </div>

          <div className="field">
            <label htmlFor="ra-msg">Customer Message</label>
            <textarea
              id="ra-msg"
              className="textarea"
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              required
            />
          </div>

          <div>
            <button type="submit" className="btn btn-primary" disabled={running}>
              <Play size={14} /> {running ? "Resolving via Gateway..." : "Run Refund Agent"}
            </button>
          </div>
        </form>

        <div className="card">
          <h2 className="card-title">Agent Execution & Gateway Traces</h2>
          {!result ? (
            <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
              Submit a customer refund request to inspect tool calls, policy decisions, and
              gateway request IDs.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                <span style={{ fontWeight: 600 }}>{result.order_id}</span>
                {result.order_status && <StatusBadge status={result.order_status} />}
                <span className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  {result.total_tokens} tokens
                </span>
              </div>
              <div className="alert alert-info">{result.final_answer}</div>
              <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                Gateway Request IDs:{" "}
                <span className="mono">{result.gateway_request_ids.join(", ")}</span>
              </div>
              <pre className="code-block">{JSON.stringify(result.tool_calls, null, 2)}</pre>
            </div>
          )}
        </div>
      </div>

      {loading ? (
        <LoadingCard label="Loading mock orders database..." />
      ) : (
        <div className="card">
          <div className="card-title" style={{ flexWrap: "wrap" }}>
            <span>
              {showAllOrders ? `All Orders (${visibleTableOrders.length})` : `Refund Queue & Tickets (${visibleTableOrders.length})`}
            </span>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 500, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={showAllOrders}
                onChange={(e) => setShowAllOrders(e.target.checked)}
              />
              Show completed orders without refund request ({orders.length - refundOrders.length})
            </label>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Order ID</th>
                  <th>Customer</th>
                  <th>Item</th>
                  <th>Amount</th>
                  <th>Age</th>
                  <th>Status</th>
                  <th>Issue / Resolution</th>
                </tr>
              </thead>
              <tbody>
                {visibleTableOrders.map((o) => (
                  <tr
                    key={o.order_id}
                    onClick={() => selectOrder(o.order_id)}
                    style={{
                      cursor: "pointer",
                      background: orderId === o.order_id ? "var(--surface-muted)" : undefined,
                    }}
                  >
                    <td className="mono">{o.order_id}</td>
                    <td>{o.customer_name}</td>
                    <td>{o.item_name}</td>
                    <td className="mono">{formatInr(o.amount_inr)}</td>
                    <td className="mono">{o.days_since_delivery}d</td>
                    <td>
                      <StatusBadge status={o.status} />
                    </td>
                    <td style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      {o.resolution_note
                        ? o.resolution_note
                        : o.reason
                          ? `Ticket: ${o.reason}`
                          : "Completed cleanly — no refund requested"}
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

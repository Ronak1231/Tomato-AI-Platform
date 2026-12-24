import { useEffect, useState, type FormEvent } from "react";
import { Play, Plus, RotateCcw, Sparkles } from "lucide-react";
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
  "ORD-1007":
    "The Truffle Mushroom Pasta arrived with non-vegan cheese despite my allergy note. Please refund ₹1,150 immediately.",
  "ORD-1008":
    "My Precision Conical Burr Grinder motor stalled with a burning smell on day 4. Please escalate for a ₹4,250 refund or replacement.",
  "ORD-1009":
    "I ordered an extra Single-Origin Roast Trio 21 days ago and never opened it. Can I get a refund?",
  "ORD-1010":
    "Checking again on my Bamboo Matcha Whisk Set (ORD-1010) — can you verify if the refund already went through?",
};

const CUSTOMER_SIMULATION_PRESETS = [
  {
    label: "+ Auto-Refund Ticket (₹580)",
    customerName: "Divya Nair",
    customerEmail: "divya@example.in",
    itemName: "Cold Coffee & Croissant Combo",
    amountInr: "580",
    daysSinceDelivery: "0",
    status: "refund_requested" as const,
    reason: "Spilled beverage packaging on arrival.",
  },
  {
    label: "+ High-Value Escalation (₹6,499)",
    customerName: "Arjun Kulkarni",
    customerEmail: "arjun@example.in",
    itemName: "Smart Brew Thermos Pro",
    amountInr: "6499",
    daysSinceDelivery: "2",
    status: "refund_requested" as const,
    reason: "Temperature sensor displays error E04 after 2 days.",
  },
  {
    label: "+ Outside 14-Day Window (28d)",
    customerName: "Sneha Gupta",
    customerEmail: "sneha@example.in",
    itemName: "Ceramic Travel Tumbler",
    amountInr: "899",
    daysSinceDelivery: "28",
    status: "refund_requested" as const,
    reason: "Bought wrong color 4 weeks ago.",
  },
  {
    label: "+ Normal Completed Order",
    customerName: "Ritik Bose",
    customerEmail: "ritik@example.in",
    itemName: "House Filter Coffee (250g)",
    amountInr: "420",
    daysSinceDelivery: "1",
    status: "delivered" as const,
    reason: "",
  },
];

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
  const [addingOrder, setAddingOrder] = useState(false);
  const [showAddForm, setShowAddForm] = useState(false);
  const [newCustomerName, setNewCustomerName] = useState("Divya Nair");
  const [newCustomerEmail, setNewCustomerEmail] = useState("divya@example.in");
  const [newItemName, setNewItemName] = useState("Cold Coffee & Croissant Combo");
  const [newAmountInr, setNewAmountInr] = useState("580");
  const [newDays, setNewDays] = useState("0");
  const [newStatus, setNewStatus] = useState<"refund_requested" | "delivered">("refund_requested");
  const [newReason, setNewReason] = useState("Spilled beverage packaging on arrival.");
  const [notice, setNotice] = useState<string | null>(null);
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
    setNotice(null);
    try {
      await apiRequest("/admin/v1/refund-agent/reset", { method: "POST" });
      setResult(null);
      await loadOrders(true);
      setNotice("Seed orders reset to default sample dataset.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reset failed.");
    }
  };

  const createCustomerOrder = async (payload: {
    customer_name: string;
    customer_email: string;
    item_name: string;
    amount_inr: number;
    days_since_delivery: number;
    status: "refund_requested" | "delivered";
    reason: string;
  }) => {
    setError(null);
    setNotice(null);
    setAddingOrder(true);
    try {
      const created = await apiRequest<OrderRow>("/admin/v1/refund-agent/orders", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      await loadOrders();
      if (created.status === "delivered" && !created.reason.trim()) {
        setShowAllOrders(true);
      }
      setOrderId(created.order_id);
      setMessage(defaultMessageForOrder(created));
      setNotice(`Added sample customer order ${created.order_id} (${created.item_name}).`);
      setShowAddForm(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add sample customer order.");
    } finally {
      setAddingOrder(false);
    }
  };

  const handleAddCustomOrder = async (e: FormEvent) => {
    e.preventDefault();
    await createCustomerOrder({
      customer_name: newCustomerName.trim(),
      customer_email: newCustomerEmail.trim() || "customer@example.in",
      item_name: newItemName.trim(),
      amount_inr: Number(newAmountInr),
      days_since_delivery: Number(newDays) || 0,
      status: newStatus,
      reason: newStatus === "refund_requested" ? newReason.trim() : newReason.trim(),
    });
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
          <>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setShowAddForm((v) => !v)}
            >
              <Plus size={14} /> {showAddForm ? "Close Customer Builder" : "Simulate Customer Order"}
            </button>
            <button type="button" className="btn btn-secondary" onClick={() => void handleReset()}>
              <RotateCcw size={14} /> Reset Seed Orders
            </button>
          </>
        }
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
            <Sparkles size={15} /> Quick Customer Order Simulator
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {CUSTOMER_SIMULATION_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={addingOrder}
                onClick={() =>
                  void createCustomerOrder({
                    customer_name: preset.customerName,
                    customer_email: preset.customerEmail,
                    item_name: preset.itemName,
                    amount_inr: Number(preset.amountInr),
                    days_since_delivery: Number(preset.daysSinceDelivery),
                    status: preset.status,
                    reason: preset.reason,
                  })
                }
              >
                {preset.label}
              </button>
            ))}
          </div>
        </div>

        {showAddForm && (
          <form
            onSubmit={handleAddCustomOrder}
            style={{
              marginTop: 8,
              paddingTop: 12,
              borderTop: "1px solid var(--border)",
              display: "flex",
              flexDirection: "column",
              gap: 12,
            }}
          >
            <div className="form-grid">
              <div className="field">
                <label htmlFor="sim-cust">Customer Name</label>
                <input
                  id="sim-cust"
                  className="input"
                  value={newCustomerName}
                  onChange={(e) => setNewCustomerName(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="sim-email">Customer Email</label>
                <input
                  id="sim-email"
                  type="email"
                  className="input"
                  value={newCustomerEmail}
                  onChange={(e) => setNewCustomerEmail(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="sim-item">Item Name</label>
                <input
                  id="sim-item"
                  className="input"
                  value={newItemName}
                  onChange={(e) => setNewItemName(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="sim-amt">Amount (INR)</label>
                <input
                  id="sim-amt"
                  type="number"
                  min={1}
                  step="0.01"
                  className="input mono"
                  value={newAmountInr}
                  onChange={(e) => setNewAmountInr(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="sim-days">Days Since Delivery</label>
                <input
                  id="sim-days"
                  type="number"
                  min={0}
                  max={365}
                  className="input mono"
                  value={newDays}
                  onChange={(e) => setNewDays(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="sim-status">Order Status</label>
                <select
                  id="sim-status"
                  className="select"
                  value={newStatus}
                  onChange={(e) => {
                    const next = e.target.value as "refund_requested" | "delivered";
                    setNewStatus(next);
                    if (next === "delivered") setNewReason("");
                  }}
                >
                  <option value="refund_requested">refund_requested (Active ticket)</option>
                  <option value="delivered">delivered (Normal completed order)</option>
                </select>
              </div>
            </div>
            <div className="field">
              <label htmlFor="sim-reason">Ticket Issue / Reason (leave blank for completed order)</label>
              <input
                id="sim-reason"
                className="input"
                value={newReason}
                onChange={(e) => setNewReason(e.target.value)}
                placeholder="e.g. Damaged item or leave empty for completed delivery"
              />
            </div>
            <div>
              <button type="submit" className="btn btn-primary btn-sm" disabled={addingOrder}>
                <Plus size={14} /> {addingOrder ? "Adding Order..." : "Create Customer Order & Select"}
              </button>
            </div>
          </form>
        )}
      </div>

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

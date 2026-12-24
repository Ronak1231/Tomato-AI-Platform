import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { getStoredToken, setStoredToken } from "../api/client";

describe("Tomato Control Plane Frontend", () => {
  beforeEach(() => {
    setStoredToken(null);
    window.history.pushState({}, "", "/");
    vi.restoreAllMocks();
  });

  it("renders bootstrap form when bootstrap_enabled is true and validates password length", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ needs_bootstrap: true, bootstrap_enabled: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Initialize Administrator Account/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Bootstrap initialization token/i), {
      target: { value: "bootstrap-secret-123456" },
    });
    fireEvent.change(screen.getByLabelText(/Work email/i), {
      target: { value: "admin@tomato.ai" },
    });
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: "short" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create Admin/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/at least 8 characters/i);
  });

  it("logs in, displays dashboard metrics, navigates to teams, and handles expired sessions", async () => {
    const overviewPayload = {
      total_requests: 42,
      succeeded_requests: 40,
      failed_requests: 2,
      success_rate: 0.9524,
      error_rate: 0.0476,
      cache_hits: 9,
      cache_hit_ratio: 0.2143,
      fallback_count: 1,
      guardrail_events: 3,
      latency_p50_ms: 18.5,
      latency_p95_ms: 42.1,
      total_tokens: 12500,
      total_cost_inr: "14.25",
      configured_budget_inr: "500.00",
      provider_distribution: [{ provider: "groq", attempts: 33, tokens: 12500, cost_inr: "14.25" }],
      team_breakdown: [
        {
          team_id: "t1",
          team_name: "Checkout",
          budget_inr: "500.00",
          spend_inr: "14.25",
          tokens: 12500,
        },
      ],
      recent_activity: [],
    };
    const teamsPayload = [
      {
        id: "t1",
        name: "Checkout",
        slug: "checkout-1a2b",
        is_active: true,
        default_provider: null,
        default_model: null,
        routing_policy: "cheapest",
        rpm: 60,
        budget_inr: "500.00",
        token_budget: null,
        spent_inr: "14.25",
        spent_tokens: 12500,
        blocked_topics: [],
        guardrail_config: {},
        active_keys: 1,
        created_at: "2026-12-23T00:00:00Z",
      },
    ];
    let expireNext = false;
    const mockOrders = [
      {
        order_id: "ORD-1001",
        customer_name: "Aarav Sharma",
        customer_email: "aarav@example.in",
        amount_inr: "649.00",
        status: "refund_requested",
        item_name: "Artisan Margherita Pizza",
        reason: "Arrived cold",
        resolution_note: "",
        days_since_delivery: 0,
      },
      {
        order_id: "ORD-1005",
        customer_name: "Rohan Verma",
        customer_email: "rohan@example.in",
        amount_inr: "450.00",
        status: "refund_requested",
        item_name: "Matcha Tasting Box",
        reason: "Charged twice on UPI",
        resolution_note: "",
        days_since_delivery: 0,
      },
      {
        order_id: "ORD-1006",
        customer_name: "Karan Malhotra",
        customer_email: "karan@example.in",
        amount_inr: "799.00",
        status: "delivered",
        item_name: "Stainless Milk Frother",
        reason: "",
        resolution_note: "Completed — delivered on time with no issue.",
        days_since_delivery: 2,
      },
    ];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/auth/status")) {
        return new Response(JSON.stringify({ needs_bootstrap: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/auth/login")) {
        return new Response(
          JSON.stringify({
            access_token: "jwt.test.token",
            user: { id: "u1", email: "admin@tomato.ai", name: "Admin", role: "admin", team_id: null },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (expireNext) {
        return new Response(
          JSON.stringify({ error: { code: "session_expired", message: "Session expired" } }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/admin/v1/overview")) {
        return new Response(JSON.stringify(overviewPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/teams")) {
        return new Response(JSON.stringify(teamsPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/teams/t1")) {
        return new Response(JSON.stringify({ ...teamsPayload[0], keys: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/providers")) {
        return new Response(
          JSON.stringify({
            global_routing_policy: "cheapest",
            global_default_provider: "groq",
            global_default_model: null,
            providers: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/admin/v1/experiments")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/shadow")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/shadow/report")) {
        return new Response(
          JSON.stringify({
            total_runs: 0,
            candidate_success_rate: 0,
            avg_primary_latency_ms: 0,
            avg_candidate_latency_ms: 0,
            avg_similarity_score: 0,
            total_primary_cost_inr: "0.0000",
            total_candidate_cost_inr: "0.0000",
            comparisons: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/mcp")) {
        return new Response(
          JSON.stringify({
            jsonrpc: "2.0",
            id: 1,
            result: {
              isError: false,
              content: [{ type: "text", text: "Checkout spent the most at INR 14.2500" }],
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/admin/v1/refund-agent/orders")) {
        if ((init?.method || "GET").toUpperCase() === "POST") {
          const parsed = JSON.parse(String(init?.body || "{}"));
          const created = {
            order_id: "ORD-9001",
            customer_name: parsed.customer_name,
            customer_email: parsed.customer_email,
            amount_inr: String(parsed.amount_inr),
            status: parsed.status,
            item_name: parsed.item_name,
            reason: parsed.reason || "",
            resolution_note: "",
            days_since_delivery: parsed.days_since_delivery || 0,
          };
          mockOrders.push(created);
          return new Response(JSON.stringify(created), {
            status: 201,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify(mockOrders), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Sign in to Control Plane/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Work email/i), {
      target: { value: "admin@tomato.ai" },
    });
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: "StrongPassword123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Sign In/i }));

    expect(await screen.findByText(/Platform Overview/i)).toBeInTheDocument();
    expect(await screen.findByText("42")).toBeInTheDocument();
    expect(screen.getByText(/18\.5 ms/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: /Tab quick guide/i })).toBeInTheDocument();
    expect(screen.getByText(/New User Quick Demo Walkthrough/i)).toBeInTheDocument();
    expect(getStoredToken()).toBe("jwt.test.token");

    fireEvent.click(screen.getByRole("link", { name: /Teams & Keys/i }));
    expect(await screen.findByText(/Create Team & Issue Key/i)).toBeInTheDocument();
    expect(await screen.findByText(/checkout-1a2b/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("link", { name: /^About$/i }));
    expect(await screen.findByText(/About Tomato AI Platform/i)).toBeInTheDocument();
    expect(screen.getByText(/Why Tomato AI Platform Exists/i)).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("link", { name: /^A\/B & Shadow$/i })[0]);
    expect(await screen.findByText(/Start A\/B Routing Experiment/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Run MCP Tool/i }));
    expect(await screen.findByText(/Checkout spent the most at INR 14\.2500/i)).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("link", { name: /^Refund Agent$/i })[0]);
    expect(await screen.findByText(/Refund Queue & Tickets \(2\)/i)).toBeInTheDocument();
    expect(screen.queryByText("ORD-1006")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/^Order$/i), { target: { value: "ORD-1005" } });
    expect((screen.getByLabelText(/Customer Message/i) as HTMLTextAreaElement).value).toMatch(
      /charged twice on UPI/i,
    );
    fireEvent.click(screen.getByRole("button", { name: /\+ Auto-Refund Ticket/i }));
    expect(await screen.findByText(/Added sample customer order ORD-9001/i)).toBeInTheDocument();
    expect((screen.getByLabelText(/Customer Message/i) as HTMLTextAreaElement).value).toMatch(
      /Spilled beverage packaging/i,
    );

    // Simulate expired session on next navigation
    expireNext = true;
    fireEvent.click(screen.getAllByRole("link", { name: /Providers & Models/i })[0]);
    await waitFor(() => {
      expect(getStoredToken()).toBeNull();
      expect(screen.getByText(/Sign in to Control Plane/i)).toBeInTheDocument();
    });
  });

  it("shows env-configured demo login credentials and signs in with one click", async () => {
    vi.stubEnv("VITE_DEMO_LOGIN_EMAIL", "judge-demo@tomato.ai");
    vi.stubEnv("VITE_DEMO_LOGIN_PASSWORD", "JudgeDemoPass123!");
    try {
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/api/auth/status")) {
          return new Response(JSON.stringify({ needs_bootstrap: false, bootstrap_enabled: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/auth/login")) {
          return new Response(
            JSON.stringify({
              access_token: "jwt.demo.token",
              user: {
                id: "u-demo",
                email: "judge-demo@tomato.ai",
                name: "Demo Judge",
                role: "admin",
                team_id: null,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/admin/v1/overview")) {
          return new Response(
            JSON.stringify({
              total_requests: 0,
              succeeded_requests: 0,
              failed_requests: 0,
              success_rate: 0,
              error_rate: 0,
              cache_hits: 0,
              cache_hit_ratio: 0,
              fallback_count: 0,
              guardrail_events: 0,
              latency_p50_ms: 0,
              latency_p95_ms: 0,
              total_tokens: 0,
              total_cost_inr: "0",
              configured_budget_inr: "0",
              provider_distribution: [],
              team_breakdown: [],
              recent_activity: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      });

      render(<App />);
      expect(await screen.findByText(/Evaluator Demo Login/i)).toBeInTheDocument();
      expect(screen.getByText("judge-demo@tomato.ai")).toBeInTheDocument();
      expect(screen.getByText("JudgeDemoPass123!")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: /Sign In with Demo Account/i }));
      expect(await screen.findByText(/Platform Overview/i)).toBeInTheDocument();
      expect(getStoredToken()).toBe("jwt.demo.token");
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it("lets evaluators paste a team API key on /sample-app and inspect live gateway headers & tokens", async () => {
    window.history.pushState({}, "", "/sample-app");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/auth/status")) {
        return new Response(JSON.stringify({ needs_bootstrap: false, bootstrap_enabled: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/v1/chat/completions")) {
        return new Response(
          JSON.stringify({
            id: "chatcmpl-demo",
            model: "openai/gpt-oss-20b",
            choices: [{ message: { role: "assistant", content: "Sample reply from Tomato Gateway!" } }],
            usage: { prompt_tokens: 18, completion_tokens: 7, total_tokens: 25 },
          }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": "req-sample-123",
              "X-Tomato-Cache": "MISS",
              "X-RateLimit-Remaining": "59",
              "X-RateLimit-Limit": "60",
            },
          },
        );
      }
      return new Response("{}", { status: 404 });
    });

    render(<App />);
    expect(await screen.findByText(/TomatoShop AI Copilot/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Gateway Base URL/i), {
      target: { value: "https://tomato-ai-gateway-3eb4.onrender.com" },
    });
    fireEvent.change(screen.getByLabelText(/Team API Key/i), {
      target: { value: "tap_test_key_123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Send via Tomato Gateway/i }));

    expect(await screen.findByText(/Sample reply from Tomato Gateway!/i)).toBeInTheDocument();
    expect(screen.getByText("req-sample-123")).toBeInTheDocument();
    expect(screen.getAllByText("MISS").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("18 / 7 / 25")).toBeInTheDocument();
  });

  it("shows cold-start warmup screen when sleeping backend fails auth check and recovers on /health/ready", async () => {
    let authCalls = 0;
    let releaseReady!: (value: Response) => void;
    const readyPending = new Promise<Response>((resolve) => {
      releaseReady = resolve;
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/auth/status")) {
        authCalls += 1;
        if (authCalls === 1) {
          throw new TypeError("Failed to fetch");
        }
        return new Response(JSON.stringify({ needs_bootstrap: false, bootstrap_enabled: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/health/live")) {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/health/ready")) {
        return readyPending;
      }
      return new Response("{}", { status: 404 });
    });

    render(<App />);
    expect(await screen.findByText(/Waking Up Tomato Cloud Stack/i)).toBeInTheDocument();

    releaseReady(
      new Response(
        JSON.stringify({ status: "ok", dependencies: { postgres: "ok", redis: "ok" } }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    expect(await screen.findByText(/Sign in to Control Plane/i)).toBeInTheDocument();
  });

  it("lets evaluators run one-click quick evaluations and inspect item outputs", async () => {
    setStoredToken("jwt.eval.token");
    window.history.pushState({}, "", "/evaluations");

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/api/auth/status")) {
        return new Response(JSON.stringify({ needs_bootstrap: false, bootstrap_enabled: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/auth/me")) {
        return new Response(
          JSON.stringify({
            id: "u1",
            email: "admin@tomato.ai",
            name: "Admin",
            role: "admin",
            team_id: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/admin/v1/prompts")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/evaluations/datasets") && method === "GET") {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/evaluations/datasets") && method === "POST") {
        return new Response(JSON.stringify({ id: "ds-quick-1" }), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/evaluations/runs") && method === "GET") {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/evaluations/runs") && method === "POST") {
        return new Response(JSON.stringify({ id: "run-quick-1", status: "completed" }), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/admin/v1/evaluations/runs/run-quick-1")) {
        return new Response(
          JSON.stringify({
            id: "run-quick-1",
            name: "Quick Refund Triage Check",
            status: "completed",
            models: ["auto"],
            summary: {
              auto: {
                model: "auto",
                prompt_version: null,
                total: 2,
                passed: 2,
                accuracy: 1,
                avg_score: 1,
                avg_latency_ms: 140.5,
                total_cost_inr: "0.0200",
                total_tokens: 90,
              },
            },
            created_at: "2026-12-24T00:00:00Z",
            results: [
              {
                id: "res-1",
                item_index: 0,
                model: "auto",
                prompt_version: null,
                output_text: "APPROVE refund immediately due to cold delivery.",
                expected_text: "approve",
                passed: true,
                score: 1,
                latency_ms: 130,
                cost_inr: "0.0100",
                tokens: 45,
                error: null,
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    render(<App />);
    expect(await screen.findByText(/Quick Sample Evaluations/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Run Quick Refund Triage \(2 items\)/i }));

    expect(await screen.findByText(/Run Item Outputs — Quick Refund Triage Check/i)).toBeInTheDocument();
    expect(screen.getByText(/APPROVE refund immediately/i)).toBeInTheDocument();
  });

  it("runs the 5-check quick verification suite on /sample-app", async () => {
    window.history.pushState({}, "", "/sample-app");
    let callCount = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/auth/status")) {
        return new Response(JSON.stringify({ needs_bootstrap: false, bootstrap_enabled: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/v1/chat/completions")) {
        callCount += 1;
        const body = JSON.parse(String(init?.body || "{}"));
        if (body.stream) {
          const encoder = new TextEncoder();
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(
                encoder.encode(
                  'data: {"model":"openai/gpt-oss-20b","choices":[{"delta":{"content":"1 2 3"}}]}\n\n',
                ),
              );
              controller.enqueue(encoder.encode("data: [DONE]\n\n"));
              controller.close();
            },
          });
          return new Response(stream, {
            status: 200,
            headers: {
              "Content-Type": "text/event-stream",
              "X-Request-ID": `req-suite-${callCount}`,
            },
          });
        }
        if (body.response_format?.type === "json_object") {
          return new Response(
            JSON.stringify({
              model: "openai/gpt-oss-20b",
              choices: [{ message: { content: '{"order_id":"ORD-1001","eligible":true}' } }],
            }),
            {
              status: 200,
              headers: { "Content-Type": "application/json", "X-Request-ID": `req-suite-${callCount}` },
            },
          );
        }
        return new Response(
          JSON.stringify({
            model: "openai/gpt-oss-20b",
            choices: [{ message: { content: "Gateway active" } }],
          }),
          {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "X-Request-ID": `req-suite-${callCount}`,
              "X-Tomato-Cache": callCount === 4 ? "HIT-EXACT" : "MISS",
            },
          },
        );
      }
      return new Response("{}", { status: 404 });
    });

    render(<App />);
    expect(await screen.findByText(/Quick 5-Test Platform Verification Suite/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Team API Key/i), {
      target: { value: "tap_suite_key_123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Run Quick 5-Test Suite/i }));

    expect(await screen.findByText(/Call 1: MISS -> Call 2: HIT-EXACT/i)).toBeInTheDocument();
    expect(await screen.findByText(/Valid JSON returned/i)).toBeInTheDocument();
    expect(screen.getAllByText("succeeded")).toHaveLength(5);
  });
});

import { Link } from "react-router-dom";
import {
  Activity,
  ArrowRight,
  BarChart3,
  Bot,
  Cpu,
  Database,
  FileCode2,
  FlaskConical,
  GitBranch,
  LayoutDashboard,
  Settings as SettingsIcon,
  Shield,
  Sparkles,
  Users,
  Wallet,
} from "lucide-react";
import { getApiBaseUrl } from "../api/client";
import { PageHeader } from "../components/UiPrimitives";

const FLOW_STEPS = [
  {
    step: "1. Authenticate & Check Limits",
    detail:
      "Every app sends an OpenAI-style request with a team API key (tap_...). Tomato checks that the key is active, within its requests-per-minute limit, and inside its monthly INR budget.",
  },
  {
    step: "2. Guardrails & Cache",
    detail:
      "Inputs are scanned for blocked topics and sensitive PII (emails, phones, Aadhaar/PAN, Hindi & English patterns). Safe exact-match repeats can return immediately from Redis/PostgreSQL cache.",
  },
  {
    step: "3. Smart Routing & Auto-Fallback",
    detail:
      "Tomato picks the configured or cheapest/fastest/best model. If a provider fails or hits rate limits, a circuit breaker trips and seamlessly fails over to a backup provider like Gemini.",
  },
  {
    step: "4. Accounting & Traceability",
    detail:
      "Final token counts and INR spend are settled atomically in PostgreSQL, while full request timings and provider attempts are recorded for the dashboard.",
  },
];

const TAB_GUIDE = [
  {
    group: "Platform",
    items: [
      {
        to: "/",
        title: "Overview",
        icon: LayoutDashboard,
        summary:
          "Your home screen at a glance: total AI requests, success rate, response speed, cache savings, total INR spend, and top active teams.",
      },
      {
        to: "/tracing",
        title: "Request Traces",
        icon: Activity,
        summary:
          "A live log of every AI request. Open any row to inspect which provider answered, whether a fallback ran, how fast it was, token count, and any error details.",
      },
      {
        to: "/usage",
        title: "Usage & Analytics",
        icon: BarChart3,
        summary:
          "Detailed charts and tables showing how many tokens and Rupees each team, provider (Groq, Gemini, etc.), and model is consuming.",
      },
      {
        to: "/budgets",
        title: "Budgets",
        icon: Wallet,
        summary:
          "View and manage monthly INR spending caps and token budgets per team so no single product team can accidentally overspend.",
      },
    ],
  },
  {
    group: "Gateway & Policies",
    items: [
      {
        to: "/teams",
        title: "Teams & Keys",
        icon: Users,
        summary:
          "Create product teams, set their monthly budgets and RPM speed limits, and issue, rotate, or revoke their tap_ API keys.",
      },
      {
        to: "/providers",
        title: "Providers & Models",
        icon: Cpu,
        summary:
          "See connected LLM providers, circuit-breaker health (closed, open, half-open), supported models, pricing, and routing policies.",
      },
      {
        to: "/cache",
        title: "Semantic Cache",
        icon: Database,
        summary:
          "Monitor how often repeated questions are served from cache (saving time and money), isolated safely per team, and clear cached entries anytime.",
      },
      {
        to: "/guardrails",
        title: "Guardrails",
        icon: Shield,
        summary:
          "Review safety rules and security events: PII masking, blocked topics, prompt-injection checks, and automatic JSON format repair.",
      },
    ],
  },
  {
    group: "AI Engineering",
    items: [
      {
        to: "/prompts",
        title: "Prompt Registry",
        icon: FileCode2,
        summary:
          "Store, edit, version, publish, and roll back reusable system prompts centrally instead of burying prompt text inside application code.",
      },
      {
        to: "/evaluations",
        title: "Evaluations",
        icon: FlaskConical,
        summary:
          "Test prompt versions and models against evaluation datasets before releasing changes, comparing quality, latency, and cost.",
      },
      {
        to: "/experiments",
        title: "A/B & Shadow",
        icon: GitBranch,
        summary:
          "Run A/B traffic-split routing experiments with winner promotion, mirror shadow requests asynchronously to candidate models, and test live MCP analytics queries.",
      },
      {
        to: "/refund-agent",
        title: "Refund Agent",
        icon: Bot,
        summary:
          "A built-in customer refund assistant that calls LLMs only through the Tomato gateway so you can test tools, routing, budgets, and traces live.",
      },
      {
        to: "/sample-app",
        title: "Sample Client App",
        icon: Sparkles,
        summary:
          "A standalone product-team demo site where evaluators paste a Team API key copied from Teams & Keys, run live AI chats or PII/cache tests, and inspect usage back in the console.",
      },
      {
        to: "/settings",
        title: "Settings",
        icon: SettingsIcon,
        summary:
          "Inspect runtime gateway configuration, create and manage console user accounts (Admin or Team User), and audit administrative actions.",
      },
    ],
  },
];

export function AboutPage() {
  const gatewayBase = getApiBaseUrl() || window.location.origin;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      <PageHeader
        title="About Tomato AI Platform"
        subtitle="What this platform is built for, how requests flow through it, and what every tab in the console does"
      />

      <div className="card">
        <div className="card-title">Why Tomato AI Platform Exists</div>
        <p style={{ margin: "0 0 10px", fontSize: 14, lineHeight: 1.65 }}>
          When dozens of product teams connect directly to different AI providers (Groq, Gemini,
          OpenAI, Anthropic, Mistral), companies quickly lose track of spending, scatter private API
          keys everywhere, suffer outages when one provider goes down, and ship inconsistent prompts
          without safety checks.
        </p>
        <p style={{ margin: 0, fontSize: 14, lineHeight: 1.65, color: "var(--text-secondary)" }}>
          <strong>Tomato AI Platform</strong> solves this with one shared, OpenAI-compatible{" "}
          <strong>LLM Gateway & Control Plane</strong>. Teams plug in one Tomato URL and team key,
          while administrators control budgets in INR (₹), rate limits, safety guardrails, caching,
          prompts, evaluations, automatic provider fallback, and real-time traces from one place.
        </p>
      </div>

      <div>
        <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 10 }}>
          How Every AI Request Works (4 Simple Steps)
        </div>
        <div className="grid-kpi">
          {FLOW_STEPS.map((item) => (
            <div key={item.step} className="card" style={{ padding: 16 }}>
              <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>{item.step}</div>
              <div style={{ fontSize: 13, color: "var(--text-secondary)", lineHeight: 1.55 }}>
                {item.detail}
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>Drop-In OpenAI Compatibility</span>
          <span className="badge badge-info">No Vendor Lock-in</span>
        </div>
        <p style={{ margin: "0 0 10px", fontSize: 13, color: "var(--text-secondary)" }}>
          Any existing Python, JavaScript, or cURL client using the OpenAI format works with Tomato
          just by changing the base URL and passing your team <code>tap_</code> key:
        </p>
        <pre
          className="mono"
          style={{
            margin: 0,
            padding: 12,
            borderRadius: 8,
            background: "#0f172a",
            color: "#e2e8f0",
            fontSize: 12,
            overflowX: "auto",
            lineHeight: 1.55,
          }}
        >{`POST ${gatewayBase}/v1/chat/completions
Authorization: Bearer <your-team-tap-key>
Content-Type: application/json

{"model": "auto", "messages": [{"role": "user", "content": "Hello!"}]}`}</pre>
      </div>

      {TAB_GUIDE.map((section) => (
        <div key={section.group} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ fontSize: 14, fontWeight: 600 }}>{section.group} Tabs</div>
          <div className="grid-2">
            {section.items.map((item) => {
              const Icon = item.icon;
              return (
                <Link
                  key={item.to}
                  to={item.to}
                  className="card"
                  style={{
                    textDecoration: "none",
                    color: "inherit",
                    display: "flex",
                    flexDirection: "column",
                    gap: 8,
                    padding: 16,
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, fontSize: 14 }}>
                      <Icon size={16} />
                      <span>{item.title}</span>
                    </div>
                    <ArrowRight size={14} style={{ color: "var(--text-muted)" }} />
                  </div>
                  <div style={{ fontSize: 13, color: "var(--text-secondary)", lineHeight: 1.55 }}>
                    {item.summary}
                  </div>
                </Link>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}

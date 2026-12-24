import { Link, useLocation } from "react-router-dom";
import { ArrowRight, HelpCircle, X } from "lucide-react";

interface GuideEntry {
  title: string;
  what: string;
  tryIt: string;
  nextTo?: string;
  nextLabel?: string;
}

const TAB_GUIDES: Record<string, GuideEntry> = {
  "/": {
    title: "Overview",
    what: "Live control-tower summary of requests, p50/p95 speed, INR spend, cache hits, and team usage.",
    tryIt: "Start by checking Providers & Models, then create a team key in Teams & Keys and test it in Sample Client App.",
    nextTo: "/teams",
    nextLabel: "Next: Create Team & Key",
  },
  "/teams": {
    title: "Teams & API Keys",
    what: "Create product teams, set monthly INR budgets and RPM rate limits, and issue or revoke tap_ API keys.",
    tryIt: "Create a team (e.g. demo-team, ₹500 budget, 60 RPM), copy its tap_... key once, then paste it in Sample Client App.",
    nextTo: "/sample-app",
    nextLabel: "Next: Test Key in Sample App",
  },
  "/providers": {
    title: "Providers & Models",
    what: "Shows configured AI providers (Groq, Gemini, OpenAI, etc.), circuit-breaker states, and routing policies.",
    tryIt: "Confirm at least Groq and Gemini show Active with green circuit breakers (Closed).",
    nextTo: "/teams",
    nextLabel: "Next: Teams & Keys",
  },
  "/usage": {
    title: "Usage & Analytics",
    what: "Breaks down exact input/output tokens and INR spend by team, provider, and model over time.",
    tryIt: "Send 2 requests from Sample Client App, then click back here to verify real token counts and Rupee cost.",
    nextTo: "/budgets",
    nextLabel: "Next: Check Budgets",
  },
  "/budgets": {
    title: "Monthly Budgets (IST)",
    what: "Tracks atomic monthly INR & token reservations and warns before a team exceeds its spending cap.",
    tryIt: "Verify team progress bars update immediately after each API call and block requests once 100% full.",
    nextTo: "/tracing",
    nextLabel: "Next: Request Traces",
  },
  "/tracing": {
    title: "Request Traces",
    what: "Per-request audit timeline showing which provider answered, cache hit/miss, fallbacks, latency, and tokens.",
    tryIt: "Click any request row to open the side drawer with individual upstream attempts and guardrail events.",
    nextTo: "/refund-agent",
    nextLabel: "Next: Refund Agent",
  },
  "/cache": {
    title: "Semantic Cache",
    what: "Saves time and money by serving repeated questions per team directly from Redis/pgvector at ₹0 cost.",
    tryIt: "Send the same prompt twice in Sample Client App (non-streaming) and watch Total Cache Hits increase.",
    nextTo: "/guardrails",
    nextLabel: "Next: Guardrails",
  },
  "/guardrails": {
    title: "Guardrails & Security",
    what: "Redacts English & Hindi PII (names, phones, Aadhaar, PAN, emails), blocks unsafe topics, and repairs JSON.",
    tryIt: "Run the 'PII Guardrail Test' scenario in Sample Client App, then refresh here to inspect the redacted metadata event.",
    nextTo: "/prompts",
    nextLabel: "Next: Prompt Registry",
  },
  "/prompts": {
    title: "Prompt Registry",
    what: "Store, version (v1, v2), publish, and roll back reusable {{variable}} prompt templates centrally.",
    tryIt: "Create a prompt with {{order_id}}, save a v2 draft, and click Publish/Rollback without any redeploy.",
    nextTo: "/evaluations",
    nextLabel: "Next: Run Evaluations",
  },
  "/evaluations": {
    title: "Evaluations",
    what: "Test datasets across models or prompt versions and compare accuracy, average latency, and INR cost.",
    tryIt: "Save the pre-filled Refund Policy QA dataset and click Execute Evaluation using model 'auto'.",
    nextTo: "/experiments",
    nextLabel: "Next: A/B & Shadow",
  },
  "/experiments": {
    title: "A/B Routing, Shadow & MCP",
    what: "Split 'auto' traffic A vs B, mirror async shadow calls to candidate models, and run live MCP spend queries.",
    tryIt: "Run the 'top_spending_team' MCP tool at the bottom, or launch an A/B split between Groq and Gemini.",
    nextTo: "/refund-agent",
    nextLabel: "Next: Refund Agent",
  },
  "/refund-agent": {
    title: "Reference Refund Agent",
    what: "An end-to-end customer refund bot whose tool calls run strictly through the Tomato Gateway.",
    tryIt: "Pick ORD-1001, paste your Team tap_... key, and click Resolve (or test failover with Chaos Fail Provider).",
    nextTo: "/tracing",
    nextLabel: "Next: Inspect Agent Traces",
  },
  "/settings": {
    title: "Settings & Access",
    what: "View active gateway flags, manage Admin / Team User logins, and review administrative audit logs.",
    tryIt: "Create a scoped team_user account to test strict cross-team isolation across prompts, evals, and traces.",
    nextTo: "/about",
    nextLabel: "Read Full Guide",
  },
  "/about": {
    title: "About & Demo Guide",
    what: "Plain-English overview of why Tomato exists, how the 4-stage pipeline runs, and every console feature.",
    tryIt: "Use this page anytime as a quick reference map to jump straight to any capability.",
    nextTo: "/",
    nextLabel: "Back to Overview",
  },
};

export function TabGuide({ onDismiss }: { onDismiss: () => void }) {
  const { pathname } = useLocation();
  const guide = TAB_GUIDES[pathname];
  if (!guide) return null;

  return (
    <div className="tab-guide-card" role="region" aria-label="Tab quick guide">
      <div style={{ display: "flex", gap: 10, alignItems: "flex-start", flex: "1 1 320px", minWidth: 0 }}>
        <HelpCircle size={18} style={{ color: "var(--info)", marginTop: 2, flexShrink: 0 }} />
        <div style={{ fontSize: 13, lineHeight: 1.5 }}>
          <div>
            <strong>{guide.title}:</strong> {guide.what}
          </div>
          <div style={{ color: "var(--text-secondary)", fontSize: 12, marginTop: 2 }}>
            <strong>Try this:</strong> {guide.tryIt}
          </div>
        </div>
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
        {guide.nextTo && guide.nextLabel && (
          <Link to={guide.nextTo} className="btn btn-secondary btn-sm" style={{ textDecoration: "none" }}>
            {guide.nextLabel} <ArrowRight size={13} />
          </Link>
        )}
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onDismiss}
          title="Hide quick guide"
          aria-label="Hide quick guide"
        >
          <X size={14} />
        </button>
      </div>
    </div>
  );
}

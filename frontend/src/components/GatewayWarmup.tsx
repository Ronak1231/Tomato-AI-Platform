import { RefreshCw } from "lucide-react";

export interface WarmupProgress {
  attempt: number;
  elapsedSeconds: number;
  gatewayUp: boolean;
  postgresUp: boolean;
  redisUp: boolean;
  timedOut: boolean;
}

export function GatewayWarmup({
  progress,
  onRetry,
  inline = false,
}: {
  progress: WarmupProgress;
  onRetry?: () => void;
  inline?: boolean;
}) {
  const readyCount =
    (progress.gatewayUp ? 1 : 0) + (progress.postgresUp ? 1 : 0) + (progress.redisUp ? 1 : 0);
  const pct = Math.min(95, Math.max(12, Math.round((readyCount / 3) * 75 + Math.min(progress.elapsedSeconds, 45) * 0.45)));

  const card = (
    <div className={inline ? "card" : "warmup-card"} style={inline ? { background: "#0f172a", color: "#f8fafc", border: "1px solid #1e293b" } : undefined}>
      <div style={{ display: "flex", alignItems: "center", gap: 14, marginBottom: 16 }}>
        <div className="warmup-orbit" aria-hidden="true">
          <div className="warmup-ring" />
          <div className="warmup-ring-inner" />
          <span style={{ fontWeight: 700, fontSize: 15, color: "#fff" }}>T</span>
        </div>
        <div>
          <div style={{ fontWeight: 700, fontSize: 16 }}>Waking Up Tomato Cloud Stack</div>
          <div style={{ fontSize: 12, color: "#94a3b8", marginTop: 2 }}>
            Free-tier Render, Neon &amp; Redis sleep when idle (usually ~20–50s to wake)
          </div>
        </div>
      </div>

      <div className="warmup-bar" style={{ marginBottom: 14 }}>
        <div className="warmup-bar-fill" style={{ width: `${readyCount === 3 ? 100 : pct}%` }} />
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 13 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className={`warmup-dot ${progress.gatewayUp ? "warmup-dot-ok" : "warmup-dot-wait"}`} />
            Render FastAPI Gateway
          </span>
          <span className="mono" style={{ fontSize: 12, color: progress.gatewayUp ? "#34d399" : "#fbbf24" }}>
            {progress.gatewayUp ? "Awake" : "Booting container..."}
          </span>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className={`warmup-dot ${progress.postgresUp ? "warmup-dot-ok" : "warmup-dot-wait"}`} />
            Neon PostgreSQL (pgvector)
          </span>
          <span className="mono" style={{ fontSize: 12, color: progress.postgresUp ? "#34d399" : "#94a3b8" }}>
            {progress.postgresUp ? "Connected" : progress.gatewayUp ? "Waking DB..." : "Waiting"}
          </span>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className={`warmup-dot ${progress.redisUp ? "warmup-dot-ok" : "warmup-dot-wait"}`} />
            Upstash TLS Redis
          </span>
          <span className="mono" style={{ fontSize: 12, color: progress.redisUp ? "#34d399" : "#94a3b8" }}>
            {progress.redisUp ? "Connected" : progress.gatewayUp ? "Checking..." : "Waiting"}
          </span>
        </div>
      </div>

      <div
        style={{
          marginTop: 14,
          paddingTop: 12,
          borderTop: "1px solid #1e293b",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 10,
          flexWrap: "wrap",
          fontSize: 12,
          color: "#94a3b8",
        }}
      >
        <span className="mono">
          Check #{progress.attempt} · {progress.elapsedSeconds}s elapsed
        </span>
        {onRetry && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={onRetry}>
            <RefreshCw size={13} /> {progress.timedOut ? "Retry Wakeup" : "Check Now"}
          </button>
        )}
      </div>

      {progress.timedOut && (
        <div className="alert alert-error" style={{ marginTop: 12 }}>
          <span>
            Stack did not finish waking within 75s. Click Retry Wakeup or verify Render &amp; Neon status.
          </span>
        </div>
      )}
    </div>
  );

  if (inline) return card;
  return <div className="warmup-shell">{card}</div>;
}

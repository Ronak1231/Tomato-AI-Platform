import { useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { ApiClientError } from "../api/client";

export function LoginPage() {
  const { user, needsBootstrap, bootstrapEnabled, login, bootstrap } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("Platform Admin");
  const [password, setPassword] = useState("");
  const [bootstrapToken, setBootstrapToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (user) {
    return <Navigate to="/" replace />;
  }

  const showBootstrapForm = needsBootstrap && bootstrapEnabled;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!email.trim() || !password) {
      setError("Email and password are required.");
      return;
    }
    if (showBootstrapForm && password.length < 8) {
      setError("Administrator password must be at least 8 characters.");
      return;
    }
    if (showBootstrapForm && bootstrapToken.trim().length < 16) {
      setError("Bootstrap initialization token must be at least 16 characters.");
      return;
    }
    setSubmitting(true);
    try {
      if (showBootstrapForm) {
        await bootstrap(
          email.trim(),
          name.trim() || "Platform Admin",
          password,
          bootstrapToken.trim(),
        );
      } else {
        await login(email.trim(), password);
      }
      navigate("/", { replace: true });
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Authentication failed.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-wrap">
      <div className="auth-card">
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 18 }}>
          <div className="brand-mark">T</div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 16 }}>Tomato AI Platform</div>
            <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
              {showBootstrapForm ? "Initialize Administrator Account" : "Sign in to Control Plane"}
            </div>
          </div>
        </div>

        {showBootstrapForm && (
          <div className="alert alert-info" style={{ marginBottom: 14 }}>
            <span>
              Provide the server-configured <code>TAP_ADMIN_BOOTSTRAP_TOKEN</code> to create the
              initial administrator account.
            </span>
          </div>
        )}

        {needsBootstrap && !bootstrapEnabled && (
          <div className="alert alert-info" style={{ marginBottom: 14 }}>
            <span>
              No administrator exists yet and interactive bootstrap is disabled. Configure{" "}
              <code>TAP_ADMIN_BOOTSTRAP_EMAIL</code> / <code>TAP_ADMIN_BOOTSTRAP_PASSWORD</code> or{" "}
              <code>TAP_ADMIN_BOOTSTRAP_TOKEN</code> on the server.
            </span>
          </div>
        )}

        {error && (
          <div className="alert alert-error" role="alert" style={{ marginBottom: 14 }}>
            <span>{error}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          {showBootstrapForm && (
            <>
              <div className="field">
                <label htmlFor="auth-token">Bootstrap initialization token</label>
                <input
                  id="auth-token"
                  type="password"
                  className="input mono"
                  placeholder="Server TAP_ADMIN_BOOTSTRAP_TOKEN"
                  value={bootstrapToken}
                  onChange={(e) => setBootstrapToken(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="auth-name">Full name</label>
                <input
                  id="auth-name"
                  className="input"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  required
                />
              </div>
            </>
          )}
          <div className="field">
            <label htmlFor="auth-email">Work email</label>
            <input
              id="auth-email"
              type="email"
              className="input"
              placeholder="admin@company.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="auth-password">Password</label>
            <input
              id="auth-password"
              type="password"
              className="input"
              placeholder={showBootstrapForm ? "Minimum 8 characters" : "Enter your password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting
              ? "Authenticating..."
              : showBootstrapForm
                ? "Create Admin & Continue"
                : "Sign In"}
          </button>
        </form>
      </div>
    </div>
  );
}

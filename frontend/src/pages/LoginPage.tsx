import { useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { ApiClientError } from "../api/client";

export function LoginPage() {
  const { user, needsBootstrap, login, bootstrap } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("Platform Admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (user) {
    return <Navigate to="/" replace />;
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!email.trim() || !password) {
      setError("Email and password are required.");
      return;
    }
    if (needsBootstrap && password.length < 8) {
      setError("Administrator password must be at least 8 characters.");
      return;
    }
    setSubmitting(true);
    try {
      if (needsBootstrap) {
        await bootstrap(email.trim(), name.trim() || "Platform Admin", password);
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
              {needsBootstrap ? "Initialize Administrator Account" : "Sign in to Control Plane"}
            </div>
          </div>
        </div>

        {needsBootstrap && (
          <div className="alert alert-info" style={{ marginBottom: 14 }}>
            <span>No users exist yet. Create the initial platform administrator account.</span>
          </div>
        )}

        {error && (
          <div className="alert alert-error" role="alert" style={{ marginBottom: 14 }}>
            <span>{error}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          {needsBootstrap && (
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
              placeholder={needsBootstrap ? "Minimum 8 characters" : "Enter your password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting
              ? "Authenticating..."
              : needsBootstrap
                ? "Create Admin & Continue"
                : "Sign In"}
          </button>
        </form>
      </div>
    </div>
  );
}

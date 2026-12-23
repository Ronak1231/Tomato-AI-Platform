import { useEffect, useState, type FormEvent } from "react";
import { UserPlus } from "lucide-react";
import { apiRequest, getApiBaseUrl } from "../api/client";
import { useAuth } from "../context/AuthContext";
import {
  ErrorBanner,
  LoadingCard,
  PageHeader,
  StatusBadge,
  formatTime,
} from "../components/UiPrimitives";

interface UserItem {
  id: string;
  email: string;
  name: string;
  role: "admin" | "team_user";
  team_id: string | null;
  is_active: boolean;
  last_login_at: string | null;
}

interface AuditItem {
  id: string;
  actor_email: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  created_at: string;
}

export function SettingsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [org, setOrg] = useState<Record<string, unknown> | null>(null);
  const [users, setUsers] = useState<UserItem[]>([]);
  const [audits, setAudits] = useState<AuditItem[]>([]);
  const [teams, setTeams] = useState<{ id: string; name: string }[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Create user
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<"admin" | "team_user">("team_user");
  const [teamId, setTeamId] = useState("");

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const settingsData = await apiRequest<Record<string, unknown>>("/admin/v1/settings");
      setOrg(settingsData);
      if (isAdmin) {
        const [u, a, t] = await Promise.all([
          apiRequest<UserItem[]>("/admin/v1/users"),
          apiRequest<AuditItem[]>("/admin/v1/audit-logs?limit=30"),
          apiRequest<{ id: string; name: string }[]>("/admin/v1/teams"),
        ]);
        setUsers(u);
        setAudits(a);
        setTeams(t);
        if (t.length > 0 && !teamId) setTeamId(t[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load settings.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [isAdmin]);

  const handleCreateUser = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await apiRequest("/admin/v1/users", {
        method: "POST",
        body: JSON.stringify({
          email: email.trim(),
          name: name.trim(),
          password,
          role,
          team_id: role === "team_user" ? teamId : null,
        }),
      });
      setEmail("");
      setName("");
      setPassword("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create user.");
    }
  };

  const gatewayUrl = getApiBaseUrl() || window.location.origin;

  return (
    <>
      <PageHeader
        title="Settings & SDK Integration"
        subtitle="Gateway runtime defaults, OpenAI SDK drop-in examples, user RBAC management, and administrative audit logs."
      />
      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {loading && !org ? (
        <LoadingCard label="Loading settings..." />
      ) : (
        <>
          <div className="grid-2">
            <div className="card">
              <h2 className="card-title">OpenAI-Compatible Quickstart</h2>
              <pre className="code-block">{`from openai import OpenAI

client = OpenAI(
    base_url="${gatewayUrl}/v1",
    api_key="tap_your_team_key",
)
resp = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Hello Tomato!"}],
)`}</pre>
            </div>

            <div className="card">
              <h2 className="card-title">Runtime Configuration</h2>
              <pre className="code-block">{JSON.stringify(org, null, 2)}</pre>
            </div>
          </div>

          {isAdmin && (
            <>
              <div className="grid-2">
                <form className="card" onSubmit={handleCreateUser}>
                  <h2 className="card-title">Add Control-Plane User</h2>
                  <div className="form-grid">
                    <div className="field">
                      <label htmlFor="u-name">Name</label>
                      <input
                        id="u-name"
                        className="input"
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        required
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="u-email">Email</label>
                      <input
                        id="u-email"
                        type="email"
                        className="input"
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                        required
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="u-pass">Password</label>
                      <input
                        id="u-pass"
                        type="password"
                        minLength={8}
                        className="input"
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                        required
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="u-role">Role</label>
                      <select
                        id="u-role"
                        className="select"
                        value={role}
                        onChange={(e) => setRole(e.target.value as "admin" | "team_user")}
                      >
                        <option value="team_user">team_user</option>
                        <option value="admin">admin</option>
                      </select>
                    </div>
                    {role === "team_user" && (
                      <div className="field" style={{ gridColumn: "1 / -1" }}>
                        <label htmlFor="u-team">Assigned Team</label>
                        <select
                          id="u-team"
                          className="select"
                          value={teamId}
                          onChange={(e) => setTeamId(e.target.value)}
                          required
                        >
                          {teams.map((t) => (
                            <option key={t.id} value={t.id}>
                              {t.name}
                            </option>
                          ))}
                        </select>
                      </div>
                    )}
                  </div>
                  <div style={{ marginTop: 12 }}>
                    <button type="submit" className="btn btn-primary">
                      <UserPlus size={14} /> Create User
                    </button>
                  </div>
                </form>

                <div className="card">
                  <h2 className="card-title">Users ({users.length})</h2>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Name</th>
                          <th>Email</th>
                          <th>Role</th>
                          <th>Last Login</th>
                        </tr>
                      </thead>
                      <tbody>
                        {users.map((u) => (
                          <tr key={u.id}>
                            <td>{u.name}</td>
                            <td className="mono" style={{ fontSize: 12 }}>
                              {u.email}
                            </td>
                            <td>
                              <StatusBadge status={u.role === "admin" ? "active" : "delivered"} />
                            </td>
                            <td style={{ fontSize: 12, color: "var(--text-muted)" }}>
                              {formatTime(u.last_login_at)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>

              <div className="card">
                <h2 className="card-title">Administrative Audit Log</h2>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Action</th>
                        <th>Actor</th>
                        <th>Resource</th>
                        <th>Timestamp</th>
                      </tr>
                    </thead>
                    <tbody>
                      {audits.map((a) => (
                        <tr key={a.id}>
                          <td className="mono">{a.action}</td>
                          <td className="mono" style={{ fontSize: 12 }}>
                            {a.actor_email || "system"}
                          </td>
                          <td className="mono" style={{ fontSize: 12 }}>
                            {a.resource_type} / {a.resource_id || "—"}
                          </td>
                          <td style={{ fontSize: 12, color: "var(--text-muted)" }}>
                            {formatTime(a.created_at)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}
        </>
      )}
    </>
  );
}

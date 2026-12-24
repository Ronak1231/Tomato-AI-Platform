import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import {
  apiRequest,
  getApiBaseUrl,
  getStoredToken,
  isWakeableNetworkError,
  registerUnauthorizedHandler,
  setStoredToken,
  waitForGatewayWarmup,
} from "../api/client";
import type { WarmupProgress } from "../components/GatewayWarmup";

export interface User {
  id: string;
  email: string;
  name: string;
  role: "admin" | "team_user";
  team_id: string | null;
}

interface AuthContextValue {
  user: User | null;
  loading: boolean;
  warmingUp: WarmupProgress | null;
  needsBootstrap: boolean;
  bootstrapEnabled: boolean;
  login: (email: string, password: string) => Promise<void>;
  bootstrap: (
    email: string,
    name: string,
    password: string,
    bootstrapToken: string,
  ) => Promise<void>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [warmingUp, setWarmingUp] = useState<WarmupProgress | null>(null);
  const [needsBootstrap, setNeedsBootstrap] = useState(false);
  const [bootstrapEnabled, setBootstrapEnabled] = useState(false);

  const loadStatusAndUser = useCallback(async () => {
    const status = await apiRequest<{ needs_bootstrap: boolean; bootstrap_enabled?: boolean }>(
      "/api/auth/status",
    );
    setNeedsBootstrap(status.needs_bootstrap);
    setBootstrapEnabled(Boolean(status.bootstrap_enabled));
    if (getStoredToken()) {
      const me = await apiRequest<User>("/api/auth/me");
      setUser(me);
    } else {
      setUser(null);
    }
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      await loadStatusAndUser();
      setWarmingUp(null);
    } catch (err) {
      if (isWakeableNetworkError(err)) {
        setWarmingUp({
          attempt: 1,
          elapsedSeconds: 0,
          gatewayUp: false,
          postgresUp: false,
          redisUp: false,
          timedOut: false,
        });
        const awake = await waitForGatewayWarmup(getApiBaseUrl(), (p) => setWarmingUp(p));
        if (awake) {
          try {
            await loadStatusAndUser();
            setWarmingUp(null);
            return;
          } catch {
            setWarmingUp(null);
          }
        } else {
          // Keep timedOut state visible so user can click Retry Wakeup.
          setUser(null);
          return;
        }
      }
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, [loadStatusAndUser]);

  useEffect(() => {
    registerUnauthorizedHandler(() => {
      setUser(null);
    });
    void refresh();
    return () => registerUnauthorizedHandler(null);
  }, [refresh]);

  const login = async (email: string, password: string) => {
    const res = await apiRequest<{ access_token: string; user: User }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    setStoredToken(res.access_token);
    setUser(res.user);
    setNeedsBootstrap(false);
  };

  const bootstrap = async (
    email: string,
    name: string,
    password: string,
    bootstrapToken: string,
  ) => {
    const res = await apiRequest<{ access_token: string; user: User }>("/api/auth/bootstrap", {
      method: "POST",
      body: JSON.stringify({ email, name, password, bootstrap_token: bootstrapToken }),
    });
    setStoredToken(res.access_token);
    setUser(res.user);
    setNeedsBootstrap(false);
  };

  const logout = async () => {
    try {
      await apiRequest("/api/auth/logout", { method: "POST" });
    } catch {
      // ignore
    }
    setStoredToken(null);
    setUser(null);
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        warmingUp,
        needsBootstrap,
        bootstrapEnabled,
        login,
        bootstrap,
        logout,
        refresh,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}

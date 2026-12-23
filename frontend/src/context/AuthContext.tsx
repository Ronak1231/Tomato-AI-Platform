import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import {
  apiRequest,
  getStoredToken,
  registerUnauthorizedHandler,
  setStoredToken,
} from "../api/client";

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
  needsBootstrap: boolean;
  login: (email: string, password: string) => Promise<void>;
  bootstrap: (email: string, name: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [needsBootstrap, setNeedsBootstrap] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const status = await apiRequest<{ needs_bootstrap: boolean }>("/api/auth/status");
      setNeedsBootstrap(status.needs_bootstrap);
      if (getStoredToken()) {
        const me = await apiRequest<User>("/api/auth/me");
        setUser(me);
      } else {
        setUser(null);
      }
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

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

  const bootstrap = async (email: string, name: string, password: string) => {
    const res = await apiRequest<{ access_token: string; user: User }>("/api/auth/bootstrap", {
      method: "POST",
      body: JSON.stringify({ email, name, password }),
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
      value={{ user, loading, needsBootstrap, login, bootstrap, logout, refresh }}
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

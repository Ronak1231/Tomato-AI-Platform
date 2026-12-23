const TOKEN_KEY = "tap_session_token";

export function getApiBaseUrl(): string {
  const raw = (import.meta.env.VITE_API_BASE_URL as string | undefined) || "";
  return raw.replace(/\/+$/, "");
}

export function getStoredToken(): string | null {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) {
      sessionStorage.setItem(TOKEN_KEY, token);
    } else {
      sessionStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // ignore storage errors in restricted environments
  }
}

export class ApiClientError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

type UnauthorizedListener = () => void;
let onUnauthorized: UnauthorizedListener | null = null;

export function registerUnauthorizedHandler(handler: UnauthorizedListener | null): void {
  onUnauthorized = handler;
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const base = getApiBaseUrl();
  const token = getStoredToken();
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && init.body && typeof init.body === "string") {
    headers.set("Content-Type", "application/json");
  }
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(`${base}${path}`, { ...init, headers });
  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const payload = isJson ? await response.json() : null;

  if (!response.ok) {
    const code = payload?.error?.code || "request_failed";
    const message = payload?.error?.message || `Request failed (${response.status})`;
    if (response.status === 401 && !path.startsWith("/api/auth/login") && !path.startsWith("/api/auth/bootstrap")) {
      setStoredToken(null);
      onUnauthorized?.();
    }
    throw new ApiClientError(response.status, code, message);
  }
  return payload as T;
}

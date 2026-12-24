import type { WarmupProgress } from "../components/GatewayWarmup";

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

export function isWakeableNetworkError(err: unknown): boolean {
  if (err instanceof ApiClientError) {
    return err.status === 502 || err.status === 503 || err.status === 504;
  }
  return err instanceof TypeError || (err instanceof Error && /fetch|network|abort/i.test(err.message));
}

export async function waitForGatewayWarmup(
  baseUrl: string,
  onProgress: (progress: WarmupProgress) => void,
  maxWaitMs = 75_000,
): Promise<boolean> {
  const cleanBase = baseUrl.replace(/\/+$/, "");
  const started = Date.now();
  let attempt = 0;

  while (Date.now() - started < maxWaitMs) {
    attempt += 1;
    const elapsedSeconds = Math.round((Date.now() - started) / 1000);
    let gatewayUp = false;
    let postgresUp = false;
    let redisUp = false;

    try {
      // Simple GET (no custom headers / cache-control) avoids extra CORS OPTIONS preflights.
      const liveCtrl = new AbortController();
      const liveTimer = setTimeout(() => liveCtrl.abort(), 15_000);
      const liveResp = await fetch(`${cleanBase}/health/live?t=${Date.now()}`, {
        signal: liveCtrl.signal,
      }).finally(() => clearTimeout(liveTimer));
      if (liveResp.ok) {
        gatewayUp = true;
        onProgress({ attempt, elapsedSeconds, gatewayUp, postgresUp, redisUp, timedOut: false });
      }
    } catch {
      onProgress({ attempt, elapsedSeconds, gatewayUp: false, postgresUp: false, redisUp: false, timedOut: false });
    }

    if (gatewayUp) {
      try {
        const readyCtrl = new AbortController();
        const readyTimer = setTimeout(() => readyCtrl.abort(), 20_000);
        const resp = await fetch(`${cleanBase}/health/ready?t=${Date.now()}`, {
          signal: readyCtrl.signal,
        }).finally(() => clearTimeout(readyTimer));

        const body = await resp.json().catch(() => null);
        const deps = body?.dependencies;
        postgresUp = deps?.postgres === "ok";
        redisUp = deps?.redis === "ok";
        onProgress({
          attempt,
          elapsedSeconds: Math.round((Date.now() - started) / 1000),
          gatewayUp,
          postgresUp,
          redisUp,
          timedOut: false,
        });
        if (resp.ok && postgresUp && redisUp) {
          return true;
        }
      } catch {
        onProgress({
          attempt,
          elapsedSeconds: Math.round((Date.now() - started) / 1000),
          gatewayUp,
          postgresUp: false,
          redisUp: false,
          timedOut: false,
        });
      }
    }

    await new Promise((resolve) => setTimeout(resolve, 1500));
  }

  onProgress({
    attempt,
    elapsedSeconds: Math.round((Date.now() - started) / 1000),
    gatewayUp: false,
    postgresUp: false,
    redisUp: false,
    timedOut: true,
  });
  return false;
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

import test from "node:test";
import assert from "node:assert/strict";
import Module from "node:module";

// Stub expo-constants before loading config/client (CommonJS compile runs requires in order).
const modAny = Module as unknown as { _load: (...args: unknown[]) => unknown };
const origLoad = modAny._load;
modAny._load = function (this: unknown, request: unknown, ...rest: unknown[]) {
  if (request === "expo-constants") {
    return {
      __esModule: true,
      default: { expoConfig: { extra: {}, hostUri: "192.168.1.20:8081" } },
    };
  }
  if (request === "react-native") {
    return { Platform: { OS: "android" } };
  }
  return origLoad.call(this, request, ...rest);
};

const client = require("../src/api/client") as typeof import("../src/api/client");
const { createSingleFlight } = require("../src/auth/authLogic") as typeof import("../src/auth/authLogic");
const { apiFetch, ApiError, setAuthInterceptors } = client;

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

test("apiFetch on 401 refreshes once via single-flight interceptor and retries with new token", async () => {
  const origFetch = globalThis.fetch;
  const authSeen: string[] = [];
  let refreshCalls = 0;

  globalThis.fetch = (async (_url: string, init?: RequestInit) => {
    const auth = (init?.headers as Record<string, string>)?.Authorization ?? "";
    authSeen.push(auth);
    if (auth === "Bearer stale-token") return jsonResponse(401, { detail: "expired" });
    if (auth === "Bearer fresh-token") return jsonResponse(200, { ok: true });
    return jsonResponse(403, { detail: "wrong" });
  }) as typeof fetch;

  const refreshSession = createSingleFlight(async () => {
    refreshCalls += 1;
    await new Promise((r) => setTimeout(r, 5));
    return "fresh-token";
  });
  setAuthInterceptors({
    refreshSession,
    getCurrentToken: () => null,
  });

  try {
    const results = await Promise.all([
      apiFetch<{ ok: boolean }>("/api/v1/documents/1", { token: "stale-token" }),
      apiFetch<{ ok: boolean }>("/api/v1/documents/2", { token: "stale-token" }),
      apiFetch<{ ok: boolean }>("/api/v1/documents/3", { token: "stale-token" }),
      apiFetch<{ ok: boolean }>("/api/v1/documents/4", { token: "stale-token" }),
    ]);
    assert.equal(results[0].ok, true);
    assert.equal(results[1].ok, true);
    assert.equal(refreshCalls, 1, "concurrent 401s share exactly one refreshSession login");
    assert.ok(authSeen.filter((h) => h === "Bearer fresh-token").length === 4);
  } finally {
    setAuthInterceptors(null);
    globalThis.fetch = origFetch;
  }
});

test("apiFetch never loops on repeated 401 (max 1 retry) and never refreshes login calls", async () => {
  const origFetch = globalThis.fetch;
  let fetchCalls = 0;
  let refreshCalls = 0;
  globalThis.fetch = (async () => {
    fetchCalls += 1;
    return jsonResponse(401, { detail: "still unauthorized" });
  }) as typeof fetch;
  setAuthInterceptors({
    refreshSession: async () => {
      refreshCalls += 1;
      return "also-bad";
    },
  });
  try {
    await assert.rejects(
      () => apiFetch("/api/v1/documents/1", { token: "bad" }),
      (e: unknown) => {
        assert.ok(e instanceof ApiError);
        assert.equal(e.status, 401);
        return true;
      },
    );
    assert.equal(fetchCalls, 2, "initial request + exactly one retry");
    assert.equal(refreshCalls, 1);

    fetchCalls = 0;
    await assert.rejects(() => apiFetch("/api/v1/auth/login", { method: "POST", body: {} }));
    assert.equal(fetchCalls, 1);
  } finally {
    setAuthInterceptors(null);
    globalThis.fetch = origFetch;
  }
});

test("apiFetch reuses already-rotated token without a second refresh call", async () => {
  const origFetch = globalThis.fetch;
  const authSeen: string[] = [];
  let refreshCalls = 0;
  globalThis.fetch = (async (_u: string, init?: RequestInit) => {
    const auth = (init?.headers as Record<string, string>)?.Authorization ?? "";
    authSeen.push(auth);
    return auth === "Bearer fresh"
      ? jsonResponse(200, { ok: true })
      : jsonResponse(401, { detail: "expired" });
  }) as typeof fetch;
  setAuthInterceptors({
    getCurrentToken: () => "fresh",
    refreshSession: async () => {
      refreshCalls += 1;
      return "fresh";
    },
  });
  try {
    const r = await apiFetch<{ ok: boolean }>("/api/v1/documents/1", { token: "stale" });
    assert.equal(r.ok, true);
    assert.equal(refreshCalls, 0);
    assert.deepEqual(authSeen, ["Bearer stale", "Bearer fresh"]);
  } finally {
    setAuthInterceptors(null);
    globalThis.fetch = origFetch;
  }
});

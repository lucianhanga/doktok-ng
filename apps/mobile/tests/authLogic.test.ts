import test from "node:test";
import assert from "node:assert/strict";

import { ApiError } from "../src/api/errors";
import {
  createSingleFlight,
  decodeJwtExpiryMs,
  parseSavedCredentials,
  runColdStart,
  shouldRefreshToken,
  type ColdStartDeps,
} from "../src/auth/authLogic";

const CREDS = { tenantId: "dev", email: "a@b.c", password: "pw" }; // pragma: allowlist secret
const USER = { id: "u1", tenant_id: "dev", email: "a@b.c", display_name: "A", role: "admin" };

function makeDeps(overrides: Partial<ColdStartDeps> = {}) {
  const calls = { deleteToken: 0, deleteCreds: 0, saveToken: 0 };
  const deps: ColdStartDeps = {
    getCredsRaw: async () => null,
    deleteCreds: async () => {
      calls.deleteCreds += 1;
    },
    deleteToken: async () => {
      calls.deleteToken += 1;
    },
    getSavedToken: async () => null,
    saveToken: async () => {
      calls.saveToken += 1;
    },
    login: async () => ({ access_token: "fresh", token_type: "bearer", expires_in: 3600, user: USER }),
    me: async () => USER,
    ...overrides,
  };
  return { deps, calls };
}

test("corrupt stored credentials JSON is deleted without throwing and bootstrap completes", async () => {
  const { deps, calls } = makeDeps({
    getCredsRaw: async () => "{not valid json",
    getSavedToken: async () => "saved-tok",
    me: async (t) => {
      assert.equal(t, "saved-tok");
      return USER;
    },
  });
  const res = await runColdStart(deps);
  assert.equal(calls.deleteCreds, 1);
  assert.equal(calls.deleteToken, 0);
  assert.equal(res.status, "signedIn");
  assert.equal(res.token, "saved-tok");
  assert.equal(res.offlineWarning, false);
});

test("corrupt creds with no usable token end signedOut (never loading)", async () => {
  const { deps } = makeDeps({ getCredsRaw: async () => "null" });
  const res = await runColdStart(deps);
  assert.equal(res.status, "signedOut");
  assert.equal(res.token, null);
});

test("offline cold start keeps valid saved token and enters signedIn with offlineWarning", async () => {
  const { deps, calls } = makeDeps({
    getCredsRaw: async () => JSON.stringify(CREDS),
    login: async () => {
      throw new ApiError(0, "cannot reach the backend");
    },
    getSavedToken: async () => "cached-token",
    me: async () => {
      throw new ApiError(0, "cannot reach the backend");
    },
  });
  const res = await runColdStart(deps);
  assert.equal(res.status, "signedIn");
  assert.equal(res.token, "cached-token");
  assert.equal(res.offlineWarning, true);
  assert.equal(calls.deleteToken, 0, "network failure must never wipe saved token");
  assert.equal(calls.deleteCreds, 0, "network failure must never wipe saved creds");
});

test("network login failure with reachable saved token recovers cleanly without offline banner", async () => {
  const { deps, calls } = makeDeps({
    getCredsRaw: async () => JSON.stringify(CREDS),
    login: async () => {
      throw new ApiError(502, "bad gateway");
    },
    getSavedToken: async () => "cached-token",
    me: async () => USER,
  });
  const res = await runColdStart(deps);
  assert.equal(res.status, "signedIn");
  assert.equal(res.token, "cached-token");
  assert.equal(res.offlineWarning, false);
  assert.equal(calls.deleteToken, 0);
});

test("401 from apiMe with expired token falls back to saved password login when not tried first or retries cleanly", async () => {
  const { deps, calls } = makeDeps({
    getCredsRaw: async () => JSON.stringify(CREDS),
    getSavedToken: async () => "expired-token",
    login: async () => ({ access_token: "new-tok", token_type: "bearer", expires_in: 3600, user: USER }),
    me: async () => {
      throw new ApiError(401, "expired");
    },
  });
  const res = await runColdStart(deps);
  assert.equal(res.status, "signedIn");
  assert.equal(res.token, "new-tok");
  assert.equal(calls.deleteCreds, 0);

  const rejected = makeDeps({
    getCredsRaw: async () => JSON.stringify(CREDS),
    getSavedToken: async () => "expired-token",
    login: async () => {
      throw new ApiError(401, "bad credentials");
    },
    me: async () => {
      throw new ApiError(401, "expired");
    },
  });
  const r2 = await runColdStart(rejected.deps);
  assert.equal(r2.status, "signedOut");
  assert.equal(rejected.calls.deleteToken, 1);
  assert.equal(rejected.calls.deleteCreds, 1, "creds rejected with explicit 401 cleared");
});

test("saved token 401 with no creds deletes token; 5xx keeps token", async () => {
  const a = makeDeps({
    getSavedToken: async () => "stale",
    me: async () => {
      throw new ApiError(401, "invalid token");
    },
  });
  const ra = await runColdStart(a.deps);
  assert.equal(ra.status, "signedOut");
  assert.equal(a.calls.deleteToken, 1);

  const b = makeDeps({
    getSavedToken: async () => "still-good",
    me: async () => {
      throw new ApiError(503, "db down");
    },
  });
  const rb = await runColdStart(b.deps);
  assert.equal(rb.status, "signedIn");
  assert.equal(rb.token, "still-good");
  assert.equal(rb.offlineWarning, true);
  assert.equal(b.calls.deleteToken, 0);
});

test("overall startup timeout prevents infinite loading splash", async () => {
  const { deps } = makeDeps({
    getCredsRaw: async () => JSON.stringify(CREDS),
    login: () => new Promise(() => {}),
    getSavedToken: async () => "cached-token",
    timeoutMs: 30,
  });
  const start = Date.now();
  const res = await runColdStart(deps);
  assert.ok(Date.now() - start < 1000);
  assert.equal(res.status, "signedIn");
  assert.equal(res.token, "cached-token");
  assert.equal(res.offlineWarning, true);
});

test("createSingleFlight dedupes concurrent callers and releases after settle or reject", async () => {
  let calls = 0;
  const releases: Array<(v: string) => void> = [];
  const sf = createSingleFlight(
    () =>
      new Promise<string>((resolve) => {
        calls += 1;
        releases.push(resolve);
      }),
  );
  const p1 = sf();
  const p2 = sf();
  const p3 = sf();
  assert.equal(calls, 1);
  releases[0]("tok-A");
  assert.equal(await p1, "tok-A");
  assert.equal(await p2, "tok-A");
  assert.equal(await p3, "tok-A");
  const p4 = sf();
  assert.equal(calls, 2);
  releases[1]("tok-B");
  assert.equal(await p4, "tok-B");

  let fails = 0;
  const failing = createSingleFlight(async () => {
    fails += 1;
    throw new Error("network");
  });
  const results = await Promise.allSettled([failing(), failing()]);
  assert.equal(fails, 1);
  assert.equal(results[0].status, "rejected");
});

test("JWT exp decode and near-expiry check", () => {
  const payload = Buffer.from(JSON.stringify({ exp: 1_800_000_100, sub: "u" })).toString("base64url");
  const jwt = `eyJhbGciOiJIUzI1NiJ9.${payload}.sig`;
  assert.equal(decodeJwtExpiryMs(jwt), 1_800_000_100_000);
  const now = 1_800_000_100_000;
  assert.equal(shouldRefreshToken(jwt, now, 120_000), true, "already expired -> refresh");
  assert.equal(
    shouldRefreshToken(`h.${Buffer.from(JSON.stringify({ exp: (now + 60_000) / 1000 })).toString("base64url")}.s`, now, 120_000),
    true,
    "<2 min remaining -> refresh",
  );
  assert.equal(
    shouldRefreshToken(`h.${Buffer.from(JSON.stringify({ exp: (now + 3_600_000) / 1000 })).toString("base64url")}.s`, now, 120_000),
    false,
    ">2 min remaining -> no refresh",
  );
  assert.equal(decodeJwtExpiryMs("not-a-jwt"), null);
  assert.equal(shouldRefreshToken("opaque", now, 120_000, now - 3_500_000), true, "opaque token 55m loginAt fallback");
});

test("parseSavedCredentials rejects wrong shapes", () => {
  assert.equal(parseSavedCredentials(JSON.stringify({ tenantId: "d" })), null);
  assert.deepEqual(parseSavedCredentials(JSON.stringify(CREDS)), CREDS);
  assert.equal(parseSavedCredentials(null), null);
});

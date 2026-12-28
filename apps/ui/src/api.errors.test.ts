import { afterEach, expect, test, vi } from "vitest";

import { ApiError, addDocumentKgLink, friendlyHttpError, putTenantAiOverride } from "./api";
import { clearSession, currentUser, hasSession, installAuthFetch, setSession } from "./session";

afterEach(() => {
  vi.unstubAllGlobals();
  clearSession();
});

test("friendlyHttpError maps 401 to session-expired and 403 to permission message", () => {
  expect(friendlyHttpError(401).message).toContain("session expired");
  expect(friendlyHttpError(403).message).not.toContain("session expired");
  expect(friendlyHttpError(403).message).toContain("permission");
  expect(friendlyHttpError(403, "editor role required").message).toBe("editor role required");
  expect(friendlyHttpError(422).message).toBe("Request failed (422).");
});

test("sendJson surfaces 401 as session expired", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ detail: "token expired" }), { status: 401 })),
  );
  const err = await putTenantAiOverride({}).catch((e: unknown) => e);
  expect(err).toBeInstanceOf(ApiError);
  expect((err as ApiError).status).toBe(401);
  expect((err as ApiError).message).toContain("session expired");
  expect((err as ApiError).message).not.toContain("permission");
});

test("sendJson surfaces 403 backend detail without saying session expired", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ detail: "administrator role required" }), { status: 403 }),
    ),
  );
  const err = await putTenantAiOverride({}).catch((e: unknown) => e);
  expect(err).toBeInstanceOf(ApiError);
  expect((err as ApiError).status).toBe(403);
  expect((err as ApiError).message).toBe("administrator role required");
  expect((err as ApiError).message).not.toContain("session expired");
});

test("sendJson 403 without detail uses permission fallback", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 403 })));
  const err = await putTenantAiOverride({}).catch((e: unknown) => e);
  expect((err as ApiError).message).toBe(
    "You don't have permission for this action (requires higher role).",
  );
});

test("sendJson extracts structured 422 code, message and violations", async () => {
  const payload = {
    detail: {
      code: "egress_not_permitted",
      message: "No-egress is on for your tenant; selections would send content off-host.",
      violations: [{ purpose: "pipeline", reason: "openai_selected", value: "openai" }],
    },
  };
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(payload), { status: 422 })));
  const err = await putTenantAiOverride({}).catch((e: unknown) => e);
  expect(err).toBeInstanceOf(ApiError);
  const apiErr = err as ApiError;
  expect(apiErr.status).toBe(422);
  expect(apiErr.message).toBe(payload.detail.message);
  expect(apiErr.code).toBe("egress_not_permitted");
  expect(apiErr.violations).toHaveLength(1);
  expect(apiErr.detail).toEqual(payload.detail);
});

test("sendJson formats FastAPI 422 detail list concisely", async () => {
  const detail = [
    { loc: ["body", "pipeline", "provider"], msg: "Input should be a valid string", type: "string" },
    { loc: ["body", "rag", "model"], msg: "Field required", type: "missing" },
    { loc: ["body", "ner"], msg: "Extra forbidden", type: "extra" },
    { loc: ["body", "keg"], msg: "Fourth error omitted", type: "extra" },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ detail }), { status: 422 })),
  );
  const err = await putTenantAiOverride({}).catch((e: unknown) => e);
  const apiErr = err as ApiError;
  expect(apiErr.message).toContain("Input should be a valid string");
  expect(apiErr.message).toContain("Field required");
  expect(apiErr.message).toContain("Extra forbidden");
  expect(apiErr.message).not.toContain("Fourth error omitted");
  expect(apiErr.message).not.toContain("session expired");
  expect(apiErr.violations).toBeUndefined();
});

test("sendJson bounds non-JSON text fallback and surfaces 400 plate detail", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("x".repeat(500), { status: 502 })));
  const badGateway = (await putTenantAiOverride({}).catch((e: unknown) => e)) as ApiError;
  expect(badGateway.message.length).toBeLessThanOrEqual(200);

  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () => new Response(JSON.stringify({ detail: "plate must be 2-20 characters" }), { status: 400 }),
    ),
  );
  const plateErr = (await addDocumentKgLink("d1", { plate: "x", predicate: "OWNS" }).catch(
    (e: unknown) => e,
  )) as ApiError;
  expect(plateErr.status).toBe(400);
  expect(plateErr.message).toBe("plate must be 2-20 characters");
});

test("403 responses never clear session or fire session-expired handler via auth fetch wrapper", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "denied" }), { status: 403 })));
  installAuthFetch();
  const onExpired = vi.fn();
  const { onSessionExpired } = await import("./session");
  onSessionExpired(onExpired);
  setSession("tok", { id: "u1", email: "u1@x.com", role: "viewer", tenant_id: "t1" });

  await expect(putTenantAiOverride({})).rejects.toBeInstanceOf(ApiError);
  expect(hasSession()).toBe(true);
  expect(currentUser()?.id).toBe("u1");
  expect(onExpired).not.toHaveBeenCalled();
});

test("401 responses through auth fetch wrapper still trigger session expiry", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "expired" }), { status: 401 })));
  installAuthFetch();
  const onExpired = vi.fn();
  const { onSessionExpired } = await import("./session");
  onSessionExpired(onExpired);
  setSession("tok", { id: "u1", email: "u1@x.com", role: "viewer", tenant_id: "t1" });

  await expect(putTenantAiOverride({})).rejects.toBeInstanceOf(ApiError);
  expect(hasSession()).toBe(false);
  expect(onExpired).toHaveBeenCalledTimes(1);
});

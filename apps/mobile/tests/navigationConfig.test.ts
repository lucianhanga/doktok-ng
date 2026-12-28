import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import Module from "node:module";

import { TAB_BACK_BEHAVIOR, linking } from "../src/navigation/linking";

const reqFromNative = Module.createRequire(
  require.resolve("@react-navigation/native/package.json"),
);
const coreDir = path.dirname(reqFromNative.resolve("@react-navigation/core/package.json"));
const { getStateFromPath } = require(path.join(coreDir, "lib/module/getStateFromPath.js")) as {
  getStateFromPath: (p: string, opts: { screens: unknown }) => NavState | undefined;
};
const reqFromCore = Module.createRequire(path.join(coreDir, "package.json"));
const { TabRouter } = reqFromCore("@react-navigation/routers") as {
  TabRouter: (opts: { backBehavior: string }) => {
    getInitialState: (opts: unknown) => TabState;
    getStateForAction: (s: TabState, action: unknown, opts: unknown) => TabState | null;
  };
};

interface NavRoute {
  name: string;
  params?: Record<string, unknown>;
  state?: NavState;
}
interface NavState {
  routes: NavRoute[];
}
interface TabState {
  routes: Array<{ name: string }>;
  index: number;
}

function resolveUrl(url: string): NavState {
  const prefix = "doktok://";
  assert.ok((linking.prefixes ?? []).includes(prefix), "doktok:// prefix configured");
  assert.ok(url.startsWith(prefix));
  const st = getStateFromPath(url.slice(prefix.length), {
    screens: (linking.config as { screens: unknown }).screens,
  });
  assert.ok(st, `expected deep link ${url} to resolve`);
  return st!;
}

test("deep links resolve document detail, pdf viewer, chat thread and main tabs", () => {
  const detail = resolveUrl("doktok://documents/detail/doc-42");
  assert.equal(detail.routes[0].name, "Documents");
  assert.equal(detail.routes[0].state?.routes[0].name, "DocumentDetail");
  assert.deepEqual(detail.routes[0].state?.routes[0].params, { id: "doc-42" });

  const pdf = resolveUrl("doktok://documents/pdf/doc-42?variant=normalized");
  assert.equal(pdf.routes[0].state?.routes[0].name, "PdfViewer");
  const pdfParams = pdf.routes[0].state?.routes[0].params;
  assert.equal(pdfParams?.id, "doc-42");
  assert.equal(pdfParams?.variant, "normalized");

  const thread = resolveUrl("doktok://chat/thread/thr-99");
  assert.equal(thread.routes[0].name, "Chat");
  assert.equal(thread.routes[0].state?.routes[0].name, "ChatThread");
  assert.deepEqual(thread.routes[0].state?.routes[0].params, { threadId: "thr-99" });

  const fresh = resolveUrl("doktok://chat/thread/new");
  assert.equal(fresh.routes[0].state?.routes[0].name, "ChatThread");
  assert.deepEqual(fresh.routes[0].state?.routes[0].params, { threadId: null });

  for (const [url, name] of [
    ["doktok://documents/list", "Documents"],
    ["doktok://scan", "Scan"],
    ["doktok://insights", "Insights"],
    ["doktok://activity", "Activity"],
  ] as const) {
    const st = resolveUrl(url);
    assert.equal(st.routes[0].name, name, `${url} -> ${name}`);
  }
});

test("Tab.Navigator backBehavior=history returns to previous tab on Back instead of exiting app", () => {
  assert.equal(TAB_BACK_BEHAVIOR, "history");
  const routeNames = ["Documents", "Scan", "Chat", "Insights", "Activity"];
  const routerOpts = { routeNames, routeParamList: {}, routeGetIdList: {}, routeParams: {} };

  const router = TabRouter({ backBehavior: TAB_BACK_BEHAVIOR });
  let state = router.getInitialState(routerOpts);
  for (const target of ["Chat", "Documents"]) {
    state = router.getStateForAction(state, { type: "JUMP_TO", payload: { name: target } }, routerOpts)!;
  }
  assert.equal(state.routes[state.index].name, "Documents");
  const afterBack = router.getStateForAction(state, { type: "GO_BACK" }, routerOpts);
  assert.ok(afterBack, "GO_BACK must be handled (app must not exit)");
  assert.equal(afterBack!.routes[afterBack!.index].name, "Chat");

  // Also demonstrate old firstRoute default would have exited (sanity that test exercises the fix).
  const oldRouter = TabRouter({ backBehavior: "firstRoute" });
  let oldState = oldRouter.getInitialState(routerOpts);
  for (const target of ["Chat", "Documents"]) {
    oldState = oldRouter.getStateForAction(oldState, { type: "JUMP_TO", payload: { name: target } }, routerOpts)!;
  }
  assert.equal(oldRouter.getStateForAction(oldState, { type: "GO_BACK" }, routerOpts), null);
});

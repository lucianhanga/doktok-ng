import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { resolveBackendUrl } from "../src/backendUrl";

test("resolveBackendUrl precedence: env > extra (non-loopback) > platform default / hostUri", () => {
  assert.equal(
    resolveBackendUrl({
      envUrl: " https://lan.doktok.example/ ",
      configBackendUrl: "http://192.168.1.5:8000",
      hostUri: "192.168.1.5:8081",
      platform: "android",
    }),
    "https://lan.doktok.example",
  );
  assert.equal(
    resolveBackendUrl({
      envUrl: "",
      configBackendUrl: "http://192.168.1.5:8000/",
      platform: "android",
    }),
    "http://192.168.1.5:8000",
  );
  assert.equal(
    resolveBackendUrl({
      configBackendUrl: "http://127.0.0.1:8000",
      platform: "android",
    }),
    "http://10.0.2.2:8000",
    "loopback extra from old app.json must not break Android emulator",
  );
  assert.equal(resolveBackendUrl({ platform: "android" }), "http://10.0.2.2:8000");
  assert.equal(resolveBackendUrl({ platform: "ios" }), "http://127.0.0.1:8000");
  assert.equal(
    resolveBackendUrl({ platform: "web", hostUri: "192.168.1.20:8081" }),
    "http://192.168.1.20:8000",
    "physical/LAN fallback derives hostname from Expo hostUri",
  );
});

test("app.json omits hardcoded loopback backendUrl and registers network security plugin", () => {
  const appJson = JSON.parse(fs.readFileSync(path.join(process.cwd(), "app.json"), "utf8")) as {
    expo: { android?: { usesCleartextTraffic?: boolean }; extra?: { backendUrl?: unknown }; plugins?: unknown[] };
  };
  assert.equal(appJson.expo.extra?.backendUrl, undefined);
  assert.notEqual(appJson.expo.android?.usesCleartextTraffic, true);
  const pluginEntry = (appJson.expo.plugins ?? []).some((p) =>
    String(Array.isArray(p) ? p[0] : p).includes("withNetworkSecurityConfig"),
  );
  assert.ok(pluginEntry, "network security config plugin registered in app.json plugins");
});

test("network security config keeps release cleartext false globally with only loopback/emulator dev overrides", async () => {
  const pluginPath = path.join(process.cwd(), "plugins", "withNetworkSecurityConfig.js");
  const mod = require(pluginPath) as {
    default?: unknown;
    NETWORK_SECURITY_CONFIG_XML: string;
    applyNetworkSecurityManifest: (manifest: { manifest: { application: Array<{ $: Record<string, string> }> } }) => unknown;
    writeNetworkSecurityConfigXml: (projectRoot: string) => string;
  };
  const plugin = (mod.default ?? mod) as (c: unknown) => unknown;
  assert.equal(typeof plugin, "function");

  const manifest = { manifest: { application: [{ $: {} as Record<string, string> }] } };
  mod.applyNetworkSecurityManifest(manifest);
  const attrs = manifest.manifest.application[0].$;
  assert.equal(attrs["android:networkSecurityConfig"], "@xml/network_security_config");
  assert.equal(attrs["android:usesCleartextTraffic"], "false");

  const xml = mod.NETWORK_SECURITY_CONFIG_XML;
  assert.match(xml, /<base-config cleartextTrafficPermitted="false">/);
  assert.equal((xml.match(/cleartextTrafficPermitted="true"/g) ?? []).length, 1, "only one scoped dev cleartext allow block");
  assert.match(xml, /10\.0\.2\.2/);
  assert.match(xml, /127\.0\.0\.1/);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "doktok-ns-test-"));
  try {
    const written = mod.writeNetworkSecurityConfigXml(tmp);
    assert.equal(fs.readFileSync(written, "utf8"), xml);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

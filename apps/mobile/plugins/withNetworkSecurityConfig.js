const fs = require("fs");
const path = require("path");
const { createRequire } = require("module");

const requireFromExpo = createRequire(require.resolve("expo/package.json"));
const { withAndroidManifest, withDangerousMod } = requireFromExpo("@expo/config-plugins");

// Global cleartext stays disabled in release; only local loopback / Android emulator bridge hosts
// may use plain HTTP for `expo start` + `adb reverse` development. LAN/production uses HTTPS.
const NETWORK_SECURITY_CONFIG_XML = `<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
  <base-config cleartextTrafficPermitted="false">
    <trust-anchors>
      <certificates src="system" />
      <certificates src="user" />
    </trust-anchors>
  </base-config>
  <domain-config cleartextTrafficPermitted="true">
    <domain includeSubdomains="false">127.0.0.1</domain>
    <domain includeSubdomains="false">localhost</domain>
    <domain includeSubdomains="false">10.0.2.2</domain>
  </domain-config>
</network-security-config>
`;

function applyNetworkSecurityManifest(doc) {
  const app = doc?.manifest?.application?.[0];
  if (app) {
    app.$ = app.$ || {};
    app.$["android:networkSecurityConfig"] = "@xml/network_security_config";
    app.$["android:usesCleartextTraffic"] = "false";
  }
  return doc;
}

function writeNetworkSecurityConfigXml(platformProjectRoot) {
  const dir = path.join(platformProjectRoot, "app", "src", "main", "res", "xml");
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "network_security_config.xml");
  fs.writeFileSync(file, NETWORK_SECURITY_CONFIG_XML, "utf8");
  return file;
}

function withNetworkSecurityConfig(config) {
  config = withAndroidManifest(config, async (cfg) => {
    applyNetworkSecurityManifest(cfg.modResults);
    return cfg;
  });
  config = withDangerousMod(config, ["android", async (cfg) => {
    writeNetworkSecurityConfigXml(cfg.modRequest.platformProjectRoot);
    return cfg;
  }]);
  return config;
}

module.exports = withNetworkSecurityConfig;
module.exports.default = withNetworkSecurityConfig;
module.exports.NETWORK_SECURITY_CONFIG_XML = NETWORK_SECURITY_CONFIG_XML;
module.exports.applyNetworkSecurityManifest = applyNetworkSecurityManifest;
module.exports.writeNetworkSecurityConfigXml = writeNetworkSecurityConfigXml;

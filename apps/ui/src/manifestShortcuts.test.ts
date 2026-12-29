import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

interface ManifestShortcut {
  name: string;
  short_name: string;
  url: string;
  icons?: Array<{ src: string }>;
}

interface WebManifest {
  scope: string;
  display: string;
  shortcuts?: ManifestShortcut[];
}

const publicDir = existsSync("public/manifest.webmanifest")
  ? "public"
  : "apps/ui/public";
const manifestPath = `${publicDir}/manifest.webmanifest`;
const manifest = JSON.parse(readFileSync(manifestPath, "utf8")) as WebManifest;

describe("PWA manifest shortcuts (#1260)", () => {
  it("is standalone and exposes Search and History shortcuts inside scope", () => {
    expect(manifest.display).toBe("standalone");
    expect(manifest.scope).toBe("/");
    expect(Array.isArray(manifest.shortcuts)).toBe(true);
    const shortcuts = manifest.shortcuts ?? [];
    expect(shortcuts.map((s) => s.name)).toEqual(["Search", "History"]);

    const urls = shortcuts.map((s) => s.url);
    expect(urls).toContain("/#/search");
    expect(urls).toContain("/#/history");

    for (const shortcut of shortcuts) {
      expect(shortcut.url.startsWith("/#/")).toBe(true);
      const parsed = new URL(shortcut.url, "https://doktok.example");
      const scopePath = new URL(manifest.scope, "https://doktok.example").pathname;
      expect(parsed.pathname.startsWith(scopePath)).toBe(true);
      expect(shortcut.icons?.[0]?.src).toBe("/icon-192.png");
    }
  });

  it("shortcut icon files exist in public/", () => {
    for (const shortcut of manifest.shortcuts ?? []) {
      for (const icon of shortcut.icons ?? []) {
        expect(existsSync(`${publicDir}${icon.src}`)).toBe(true);
      }
    }
  });
});

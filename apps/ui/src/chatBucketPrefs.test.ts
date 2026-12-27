import { beforeEach, describe, expect, test, vi } from "vitest";

import {
  addDocsToFavoriteBucket,
  getFavoriteBuckets,
  isDocumentStarred,
  removeFavoriteBucket,
  renameFavoriteBucket,
  restoreFavoriteBucket,
  toggleDocumentFavorite,
  updateFavoriteBucketDocs,
} from "./chatBucketPrefs";
import { hydratePreferences } from "./persist";

const LEGACY = "doktok.chat.buckets.v1.default";

describe("chatBucketPrefs v2 per-user store", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  test("migrates legacy tenant-only localStorage favorites on first read without duplicating", () => {
    localStorage.setItem(
      LEGACY,
      JSON.stringify({
        good: { g1: true },
        favorites: [
          { key: "k1", title: "Old saved", docIds: ["d1", "d2"], good: true, createdAt: 100 },
        ],
      }),
    );
    const favs = getFavoriteBuckets();
    expect(favs).toHaveLength(1);
    expect(favs[0]).toMatchObject({ key: "k1", title: "Old saved", docIds: ["d1", "d2"] });
    expect(getFavoriteBuckets()).toHaveLength(1);
    // v2 cache persisted
    expect(localStorage.getItem("doktok.favorites.v2.default.anon")).toContain("Old saved");
  });

  test("rename, add docs, remove favorite with exact Undo restore, and doc-list edit", () => {
    renameFavoriteBucket("missing", "Noop"); // safe no-op
    const seed = {
      good: {},
      favorites: [
        { key: "a", title: "Alpha", docIds: ["d1"], good: false, createdAt: 2 },
        { key: "b", title: "Beta", docIds: ["d2", "d3"], good: false, createdAt: 1 },
      ],
    };
    localStorage.setItem("doktok.favorites.v2.default.anon", JSON.stringify(seed));
    localStorage.setItem("doktok.favorites.v2.default.anon.migrated", "1");

    renameFavoriteBucket("b", "Renamed bucket");
    expect(getFavoriteBuckets().find((f) => f.key === "b")?.title).toBe("Renamed bucket");

    const added = addDocsToFavoriteBucket("b", ["d3", "d4"]);
    expect(added).toEqual(["d4"]); // dedupe existing d3

    const snap = removeFavoriteBucket("b");
    expect(snap?.index).toBe(1);
    expect(getFavoriteBuckets()).toHaveLength(1);
    restoreFavoriteBucket(snap!);
    const restored = getFavoriteBuckets();
    expect(restored.map((f) => f.key)).toEqual(["a", "b"]);
    expect(restored[1].docIds).toEqual(["d2", "d3", "d4"]);

    updateFavoriteBucketDocs("b", ["d2"]);
    expect(getFavoriteBuckets().find((f) => f.key === "b")?.docIds).toEqual(["d2"]);
  });

  test("single-document star toggles idempotently", () => {
    toggleDocumentFavorite("doc-9", "Tax certificate");
    expect(isDocumentStarred("doc-9")).toBe(true);
    expect(getFavoriteBuckets()[0]).toMatchObject({ key: "doc-9", docIds: ["doc-9"], title: "Tax certificate" });
    toggleDocumentFavorite("doc-9", "Tax certificate");
    expect(isDocumentStarred("doc-9")).toBe(false);
  });

  test("hydrates server-side state into favorites cache", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            "doktok.favorites.v2.default.anon": {
              good: {},
              favorites: [
                { key: "srv", title: "From server", docIds: ["dx"], good: false, createdAt: 5 },
              ],
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );
    await hydratePreferences();
    expect(getFavoriteBuckets().map((f) => f.key)).toEqual(["srv"]);
    vi.unstubAllGlobals();
  });
});


test("saveFavoriteFromChat upserts by key preserving createdAt and stores description (#1109)", async () => {
  localStorage.clear();
  const m = await import("./chatBucketPrefs");
  m.saveFavoriteFromChat({ key: "turn-key", title: "First", docIds: ["b", "a"], description: "Ans 1" });
  const created = m.getFavoriteBucketByKey("turn-key");
  expect(created?.description).toBe("Ans 1");
  expect(created?.docIds).toEqual(["b", "a"]);

  m.saveFavoriteFromChat({ key: "turn-key", title: "Updated", docIds: ["a"], description: "Ans 2" });
  const favs = m.getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(favs[0].title).toBe("Updated");
  expect(favs[0].docIds).toEqual(["a"]);
  expect(favs[0].description).toBe("Ans 2");
  expect(favs[0].createdAt).toBe(created?.createdAt);

  m.updateFavoriteBucketDescription("turn-key", "Edited description");
  expect(m.getFavoriteBucketByKey("turn-key")?.description).toBe("Edited description");
});

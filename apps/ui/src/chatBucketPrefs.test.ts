import { beforeEach, describe, expect, test, vi } from "vitest";

import {
  bucketPrefsStorageKey,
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
    expect(localStorage.getItem(bucketPrefsStorageKey())).toContain("Old saved");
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
    localStorage.setItem(bucketPrefsStorageKey(), JSON.stringify(seed));
    localStorage.setItem(`${bucketPrefsStorageKey()}.migrated`, "1");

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
            [bucketPrefsStorageKey()]: {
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

test("messageRatingKey isolates message IDs and legacy doc-set rating keys drop on load (#1390)", async () => {
  localStorage.clear();
  const m = await import("./chatBucketPrefs");
  const key = m.bucketPrefsStorageKey();
  localStorage.setItem(
    key,
    JSON.stringify({
      good: { "docA|docB": true, [m.messageRatingKey("m1")]: true },
      notGood: { "docB|docC": true, [m.messageRatingKey("m2")]: true },
      favorites: [
        { key: "docA|docB", title: "Fav", docIds: ["docA", "docB"], good: true, createdAt: 10 },
      ],
    }),
  );
  localStorage.setItem(`${key}.migrated`, "1");
  m.setBucketViewMode("list");

  expect(m.messageRatingKey("m1")).toBe("msg:m1");
  expect(m.getMessageRating("m1")).toBe("good");
  expect(m.getMessageRating("m2")).toBe("bad");
  expect(m.getMessageRating("m3")).toBeNull();
  expect(m.isMessageRatedGood("m1")).toBe(true);
  expect(m.isMessageRatedNotGood("m2")).toBe(true);
  expect(m.getFavoriteBuckets()).toHaveLength(1);
  expect(m.getBucketViewMode()).toBe("list");
  expect(m.getFavoriteBuckets()[0].docIds).toEqual(["docA", "docB"]);

  // Legacy non-msg: keys are also stripped from persisted storage on load.
  const persisted = JSON.parse(localStorage.getItem(key) || "{}");
  expect(Object.keys(persisted.good)).toEqual([m.messageRatingKey("m1")]);
  expect(Object.keys(persisted.notGood)).toEqual([m.messageRatingKey("m2")]);
  expect(persisted.favorites).toHaveLength(1);

  // Good and Not good remain mutually exclusive per message key.
  m.setMessageRating("m1", "bad");
  expect(m.getMessageRating("m1")).toBe("bad");
  expect(m.isMessageRatedGood("m1")).toBe(false);
  m.setMessageRating("m1", "good");
  expect(m.getMessageRating("m1")).toBe("good");
  expect(m.isMessageRatedNotGood("m1")).toBe(false);
  m.setMessageRating("m1", null);
  expect(m.getMessageRating("m1")).toBeNull();
  expect(m.getMessageRating("m2")).toBe("bad");
  m.setBucketViewMode("big");
});

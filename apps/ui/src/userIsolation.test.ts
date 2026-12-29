import { afterEach, beforeEach, expect, test } from "vitest";

import {
  bucketPrefsStorageKey,
  getFavoriteBuckets,
  saveFavoriteFromChat,
} from "./chatBucketPrefs";
import { loadJSON, scopedLocalStorageKey, scopedUserKey } from "./persist";
import { clearSession, setSession } from "./session";
import {
  chatDraftStorageKey,
  lastThreadStorageKey,
} from "./userScope";

const ALICE = { id: "u-alice", email: "alice@a.test", role: "editor", tenant_id: "t-a" };
const BOB = { id: "u-bob", email: "bob@a.test", role: "viewer", tenant_id: "t-a" };

beforeEach(() => {
  clearSession();
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  clearSession();
  localStorage.clear();
  sessionStorage.clear();
});

test("scoped key helpers namespace by tenant + principal (+ thread for drafts) without colliding", () => {
  expect(scopedUserKey("base", "t-a", "u1")).toBe(scopedLocalStorageKey("base", "t-a", "u1"));
  expect(scopedUserKey("base", "t-a", "u1")).not.toBe(scopedUserKey("base", "t-b", "u1"));
  expect(scopedUserKey("base", "t-a", "u1")).not.toBe(scopedUserKey("base", "t-a", "u2"));
  expect(scopedUserKey("base", "t.a", "u.1")).toContain("t.a.u.1");

  const aDraft = chatDraftStorageKey("t-a", "u-alice", null);
  const bDraft = chatDraftStorageKey("t-a", "u-bob", null);
  const aThreadDraft = chatDraftStorageKey("t-a", "u-alice", "th-1");
  expect(new Set([aDraft, bDraft, aThreadDraft]).size).toBe(3);

  const aLast = lastThreadStorageKey("t-a", "u-alice");
  const bLast = lastThreadStorageKey("t-a", "u-bob");
  expect(aLast).not.toBe(bLast);
});

test("logout and user switch clear session drafts so user B never sees user A unsent text", () => {
  setSession("tok-a", ALICE);
  const aKey = chatDraftStorageKey("t-a", "u-alice", null);
  sessionStorage.setItem(aKey, "unsent salary question");

  // Same user re-setting session (e.g. fresh JWT from password change) keeps drafts.
  setSession("tok-a2", ALICE);
  expect(sessionStorage.getItem(aKey)).toBe("unsent salary question");

  // Switching to user B clears composer drafts.
  setSession("tok-b", BOB);
  expect(sessionStorage.getItem(aKey)).toBeNull();

  // Logout clears any remaining session drafts (including legacy un-namespaced key).
  sessionStorage.setItem(chatDraftStorageKey("t-a", "u-bob", "th-9"), "bob draft");
  sessionStorage.setItem("doktok.chat.composerDraft", "legacy draft");
  clearSession();
  expect(sessionStorage.getItem(chatDraftStorageKey("t-a", "u-bob", "th-9"))).toBeNull();
  expect(sessionStorage.getItem("doktok.chat.composerDraft")).toBeNull();
});

test("chatBucketPrefs migrates prior per-user v2 favorites once without leaking into another user", () => {
  const aV2Key = "doktok.favorites.v2.t-a.u-alice";
  localStorage.setItem(
    aV2Key,
    JSON.stringify({
      good: { k1: true },
      favorites: [{ key: "k1", title: "Alice fav", docIds: ["d1"], good: true, createdAt: 10 }],
    }),
  );

  setSession("tok-a", ALICE);
  expect(getFavoriteBuckets().map((f) => f.title)).toEqual(["Alice fav"]);
  expect(localStorage.getItem(`${bucketPrefsStorageKey()}.migrated`)).toBe("1");

  // One-time flag per principal: editing Alice's v3 list is not re-merged from stale v2 later.
  saveFavoriteFromChat({ key: "k2", title: "Alice second", docIds: ["d2"] });
  expect(getFavoriteBuckets()).toHaveLength(2);

  // Bob on the same browser gets his own v3 key, his own migration flag, and none of Alice's favorites.
  setSession("tok-b", BOB);
  const bKey = bucketPrefsStorageKey();
  expect(bKey).not.toBe(aV2Key);
  expect(getFavoriteBuckets()).toEqual([]);
  expect(localStorage.getItem(`${bKey}.migrated`)).toBe("1");

  saveFavoriteFromChat({ key: "bob-f", title: "Bob fav", docIds: ["db"] });
  expect(getFavoriteBuckets().map((f) => f.key)).toEqual(["bob-f"]);
  expect(loadJSON<{ favorites: unknown[] }>(bKey, { favorites: [] }).favorites).toHaveLength(1);
  expect(localStorage.getItem(aV2Key)).toContain("Alice fav");
});

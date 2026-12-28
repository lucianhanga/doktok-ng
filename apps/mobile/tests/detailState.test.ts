import test from "node:test";
import assert from "node:assert/strict";

import {
  idleSlice,
  sliceFailed,
  sliceLoaded,
} from "../src/screens/detailState";

test("fetch failure records error instead of fake empty content/entities and preserves old data", () => {
  const content0 = idleSlice<string>();
  const failedContent = sliceFailed(content0, "network down");
  assert.equal(failedContent.data, null, "failed content stays null, never '' (fake empty)");
  assert.equal(failedContent.error, "network down");

  const entities0 = idleSlice<string[]>();
  const failedEntities = sliceFailed(entities0, "401 unauthorized");
  assert.equal(failedEntities.data, null, "failed entities stay null, never [] (fake empty)");
  assert.equal(failedEntities.error, "401 unauthorized");

  const loaded = sliceLoaded(["existing"]);
  const refreshFailed = sliceFailed(loaded, "timeout");
  assert.deepEqual(refreshFailed.data, ["existing"]);
  assert.equal(refreshFailed.error, "timeout");
});

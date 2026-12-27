import { expect, test } from "vitest";
import { computePredicateVisibleNodeIds, DEFAULT_MEANINGFUL_PREDICATES } from "./kgGraphFilters";

test("default meaningful predicates exclude postal-code and broad noise links", () => {
  expect(DEFAULT_MEANINGFUL_PREDICATES).not.toContain("HAS_POSTAL_CODE");
  expect(DEFAULT_MEANINGFUL_PREDICATES).not.toContain("RELATED_TO");
  expect(DEFAULT_MEANINGFUL_PREDICATES).toContain("EMPLOYED_BY");
  expect(DEFAULT_MEANINGFUL_PREDICATES).toContain("INSURED_BY");
});

test("computePredicateVisibleNodeIds keeps enabled edge endpoints plus anchors only", () => {
  const edges = [
    { src: "a", dst: "b", predicate: "EMPLOYED_BY" },
    { src: "a", dst: "c", predicate: "HAS_POSTAL_CODE" },
    { src: "c", dst: "d", predicate: "HAS_POSTAL_CODE" },
  ];
  const keep = new Set(["anchor"]);
  const vis = computePredicateVisibleNodeIds(edges, new Set(["EMPLOYED_BY"]), keep);
  expect(vis.has("a")).toBe(true);
  expect(vis.has("b")).toBe(true);
  expect(vis.has("c")).toBe(false);
  expect(vis.has("d")).toBe(false);
  expect(vis.has("anchor")).toBe(true);
});

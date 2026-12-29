import { describe, expect, it } from "vitest";

import {
  changedNodeIds,
  collectRules,
  emptySearchAst,
  findNodeById,
  findPathById,
  formatFormula,
  highlightParts,
  insertAtPath,
  removeById,
  STARTER_PRESETS,
  toggleGroupCombinator,
  toggleGroupNot,
  updateValueById,
  type SearchGroup,
} from "./searchAst";

function sampleAst(): SearchGroup {
  return {
    kind: "group",
    id: "root",
    combinator: "and",
    not: false,
    children: [
      { kind: "rule", id: "r1", field: "title", operator: "contains", value: "Lucian" },
      {
        kind: "group",
        id: "g1",
        combinator: "or",
        not: true,
        children: [
          { kind: "rule", id: "r2", field: "title", operator: "contains", value: "daniel" },
          { kind: "rule", id: "r3", field: "title", operator: "contains", value: "viviana" },
        ],
      },
      {
        kind: "group",
        id: "g2",
        combinator: "or",
        not: false,
        children: [
          { kind: "rule", id: "r4", field: "any", operator: "contains", value: "KFZ" },
          { kind: "rule", id: "r5", field: "any", operator: "contains", value: "PKW" },
        ],
      },
    ],
  };
}

describe("searchAst pure helpers", () => {
  it("formats the canonical formula exactly", () => {
    expect(formatFormula(sampleAst())).toBe(
      'title:"Lucian" AND NOT (title:"daniel" OR title:"viviana") AND ("KFZ" OR "PKW")',
    );
    expect(formatFormula(emptySearchAst())).toBe("*");
  });

  it("formats tag, date, regex, and value2 variants", () => {
    const g: SearchGroup = {
      kind: "group",
      id: "root",
      combinator: "and",
      not: false,
      children: [
        { kind: "rule", id: "t1", field: "tag", operator: "has", value: "My Tag" },
        { kind: "rule", id: "t2", field: "tag", operator: "not_contains", value: "junk" },
        { kind: "rule", id: "d1", field: "document_date", operator: "between", value: "", value2: "2026-12-31" },
        { kind: "rule", id: "r1", field: "entity", operator: "regex", value: "^All" },
      ],
    };
    expect(formatFormula(g)).toBe(
      'tag:"My Tag" AND NOT tag~"junk" AND doc_date:..2026-12-31 AND entity:/^All/',
    );
  });

  it("removeById + findPathById + insertAtPath round-trips exact JSON and never mutates input", () => {
    const root = sampleAst();
    const snapshot = JSON.stringify(root);
    const path = findPathById(root, "r2");
    expect(path).toEqual([1, 0]);
    const removedNode = findNodeById(root, "r2");
    expect(removedNode).not.toBeNull();

    const afterRemove = removeById(root, "r2");
    expect(afterRemove).not.toBe(root);
    expect(findNodeById(afterRemove, "r2")).toBeNull();
    expect(JSON.stringify(root)).toBe(snapshot);

    const restored = insertAtPath(afterRemove, path ?? [], removedNode!);
    expect(restored).toEqual(root);
    expect(JSON.stringify(root)).toBe(snapshot);
  });

  it("insertAtPath clamps out-of-range indices and restores root snapshot", () => {
    const root = sampleAst();
    const removed = findNodeById(root, "r4")!;
    const afterRemove = removeById(root, "r4");
    const big = insertAtPath(afterRemove, [999, 99], removed);
    expect(big.children[0].id).toBe("r1");
    expect(big.children[big.children.length - 1].id).toBe("r4");
    // Path [1, 0] now inserts into first child group (g1) index 0 (clamped).
    const intoNested = insertAtPath(afterRemove, [1, 99], removed);
    const g1 = intoNested.children[1] as SearchGroup;
    expect(g1.children[g1.children.length - 1].id).toBe("r4");

    const empty = emptySearchAst();
    expect(insertAtPath(empty, [], root)).toEqual(root);
  });

  it("root removal resets to emptySearchAst", () => {
    expect(removeById(sampleAst(), "root")).toEqual(emptySearchAst());
  });

  it("updateValueById updates only target value and keeps value2 unless provided", () => {
    const root = sampleAst();
    const next = updateValueById(root, "r1", "Markus") as SearchGroup;
    expect((next.children[0] as { value: string }).value).toBe("Markus");
    expect(root.children[0].id).toBe("r1");
    expect((root.children[0] as { value: string }).value).toBe("Lucian");

    const withBetween = updateValueById(next, "r1", "x", "y") as SearchGroup;
    expect((withBetween.children[0] as { value2?: string }).value2).toBe("y");
  });

  it("toggleGroupCombinator and toggleGroupNot toggle target group immutably", () => {
    const root = sampleAst();
    const orRoot = toggleGroupCombinator(root, "root") as SearchGroup;
    expect(orRoot.combinator).toBe("or");
    expect(root.combinator).toBe("and");

    const notG1 = toggleGroupNot(root, "g1") as SearchGroup;
    expect((notG1.children[1] as SearchGroup).not).toBe(false);
    expect((root.children[1] as SearchGroup).not).toBe(true);
  });

  it("collectRules returns leaves in order", () => {
    expect(collectRules(sampleAst()).map((r) => r.id)).toEqual(["r1", "r2", "r3", "r4", "r5"]);
  });

  it("changedNodeIds highlights ONLY the edited chip on value edit, and new/changed on LLM delta", () => {
    const prev = sampleAst();
    const edited = updateValueById(prev, "r1", "Markus") as SearchGroup;
    expect(Array.from(changedNodeIds(prev, edited))).toEqual(["r1"]);

    const withNew: SearchGroup = {
      ...prev,
      children: [...prev.children, { kind: "rule", id: "r9", field: "any", operator: "contains", value: "LKW" }],
    };
    const changed = changedNodeIds(prev, withNew);
    expect(changed.has("r9")).toBe(true);
    expect(changed.has("root")).toBe(true); // parent child-id list changed
    expect(changed.has("r1")).toBe(false);
  });

  it("highlightParts splits case-insensitively, merges overlaps, and returns plain segments", () => {
    const parts = highlightParts("Lucian und LUKAS und <b>tag</b>", ["lukas", "lucian und lukas"]);
    expect(parts.filter((p) => p.hit).map((p) => p.text)).toEqual(["Lucian und LUKAS"]);
    expect(parts.map((p) => p.text).join("")).toBe("Lucian und LUKAS und <b>tag</b>");
  });

  it("starter presets build valid groups with clean formulas", () => {
    for (const preset of STARTER_PRESETS) {
      const ast = preset.build();
      expect(ast.kind).toBe("group");
      expect(formatFormula(ast).length).toBeGreaterThan(3);
    }
  });
});

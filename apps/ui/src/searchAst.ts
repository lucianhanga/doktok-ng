export type SearchField =
  | "any"
  | "title"
  | "summary"
  | "entity"
  | "tag"
  | "ingestion_date"
  | "document_date";

export type SearchOperator =
  | "contains"
  | "not_contains"
  | "regex"
  | "has"
  | "between"
  | "on"
  | "before"
  | "after";

export interface SearchRule {
  kind: "rule";
  id: string;
  field: SearchField;
  operator: SearchOperator;
  value: string;
  value2?: string;
}

export interface SearchGroup {
  kind: "group";
  id: string;
  combinator: "and" | "or";
  not: boolean;
  children: SearchAstNode[];
}

export type SearchAstNode = SearchGroup | SearchRule;

export function cloneAst<T extends SearchAstNode>(node: T): T {
  return JSON.parse(JSON.stringify(node)) as T;
}

export function emptySearchAst(): SearchGroup {
  return { kind: "group", id: "root", combinator: "and", not: false, children: [] };
}

export function isSearchGroup(v: unknown): v is SearchGroup {
  return Boolean(v && typeof v === "object" && (v as { kind?: unknown }).kind === "group");
}

export function isSearchAstLike(v: unknown): v is SearchAstNode {
  if (!v || typeof v !== "object") return false;
  const kind = (v as { kind?: unknown }).kind;
  return kind === "group" || kind === "rule";
}

export function findNodeById(root: SearchAstNode, id: string): SearchAstNode | null {
  if (root.id === id) return root;
  if (root.kind === "group") {
    for (const child of root.children) {
      const found = findNodeById(child, id);
      if (found) return found;
    }
  }
  return null;
}

/** Child-index path from root down to `id` (root itself -> []). */
export function findPathById(
  root: SearchAstNode,
  id: string,
  prefix: number[] = [],
): number[] | null {
  if (root.id === id) return prefix;
  if (root.kind === "group") {
    for (let i = 0; i < root.children.length; i++) {
      const p = findPathById(root.children[i], id, [...prefix, i]);
      if (p) return p;
    }
  }
  return null;
}

export function removeById(root: SearchGroup, id: string): SearchGroup {
  if (root.id === id) return emptySearchAst();
  const walk = (node: SearchAstNode): SearchAstNode | null => {
    if (node.id === id) return null;
    if (node.kind === "rule") return { ...node };
    return { ...node, children: node.children.map(walk).filter((c): c is SearchAstNode => c !== null) };
  };
  const out = walk(root);
  return isSearchGroup(out) ? out : emptySearchAst();
}

/** Re-insert a removed node at its former child-index path (indices clamped to current bounds). */
export function insertAtPath(
  root: SearchGroup,
  path: number[],
  node: SearchAstNode,
): SearchGroup {
  if (!path || path.length === 0) {
    return node.kind === "group" ? cloneAst(node) : cloneAst(root);
  }
  const idx = Math.max(0, Math.min(Math.trunc(Number(path[0]) || 0), root.children.length));
  const children = root.children.map((c) => cloneAst(c));
  if (path.length === 1) {
    children.splice(idx, 0, cloneAst(node));
  } else if (children[idx] && children[idx].kind === "group") {
    children[idx] = insertAtPath(children[idx] as SearchGroup, path.slice(1), node);
  } else {
    // Parent slot changed shape meanwhile: still insert the restored node at the parent slot.
    children.splice(idx, 0, cloneAst(node));
  }
  return { ...root, children };
}

export function updateValueById(
  root: SearchAstNode,
  id: string,
  value: string,
  value2?: string,
): SearchAstNode {
  if (root.kind === "rule") {
    if (root.id !== id) return { ...root };
    const next: SearchRule = { ...root, value };
    if (value2 !== undefined) next.value2 = value2;
    return next;
  }
  return { ...root, children: root.children.map((c) => updateValueById(c, id, value, value2)) };
}

export function toggleGroupCombinator(root: SearchAstNode, id: string): SearchAstNode {
  if (root.kind === "rule") return { ...root };
  const combinator = root.id === id ? (root.combinator === "and" ? "or" : "and") : root.combinator;
  return { ...root, combinator, children: root.children.map((c) => toggleGroupCombinator(c, id)) };
}

export function toggleGroupNot(root: SearchAstNode, id: string): SearchAstNode {
  if (root.kind === "rule") return { ...root };
  const not = root.id === id ? !root.not : root.not;
  return { ...root, not, children: root.children.map((c) => toggleGroupNot(c, id)) };
}

export function collectRules(root: SearchAstNode): SearchRule[] {
  if (root.kind === "rule") return [root];
  return root.children.flatMap((c) => collectRules(c));
}

export function leafActive(rule: SearchRule): boolean {
  if (rule.operator === "between") {
    return Boolean(String(rule.value || "").trim() || String(rule.value2 || "").trim());
  }
  return Boolean(String(rule.value || "").trim());
}

export function hasActiveContent(node: SearchAstNode): boolean {
  if (node.kind === "rule") return leafActive(node);
  return node.children.some((c) => hasActiveContent(c));
}

function escapeQuote(text: string): string {
  return text.replace(/"/g, '\\"');
}

function quoteVal(text: string): string {
  return /[\s:"]/.test(text) ? `"${escapeQuote(text)}"` : text;
}

function formatRuleText(r: SearchRule): string {
  const val = (r.value || "").trim();
  const val2 = (r.value2 || "").trim();
  if (r.field === "tag") {
    if (r.operator === "has") return `tag:${quoteVal(val)}`;
    if (r.operator === "not_contains") return `NOT tag~"${escapeQuote(val)}"`;
    return `tag~"${escapeQuote(val)}"`;
  }
  if (r.field === "ingestion_date" || r.field === "document_date") {
    const dp = r.field === "ingestion_date" ? "ingested" : "doc_date";
    if (r.operator === "between") return `${dp}:${val}..${val2}`;
    if (r.operator === "after") return `${dp}>${val}`;
    if (r.operator === "before") return `${dp}<${val}`;
    return `${dp}:${val}`;
  }
  const prefix = r.field === "any" ? "" : `${r.field}:`;
  if (r.operator === "regex") return `${prefix}/${r.value}/`;
  if (r.operator === "not_contains") return `NOT ${prefix}"${escapeQuote(val)}"`;
  return `${prefix}"${escapeQuote(val)}"`;
}

export function formatFormula(node: SearchAstNode): string {
  if (node.kind === "rule") return leafActive(node) ? formatRuleText(node) : "*";
  const kids = node.children.filter((ch) => hasActiveContent(ch));
  if (!kids.length) return node.not ? "NOT (*)" : "*";
  const comb = node.combinator === "or" ? " OR " : " AND ";
  const inner = kids
    .map((k) => {
      const sub = formatFormula(k);
      if (k.kind === "group" && !k.not) {
        const subKids = k.children.filter((c) => hasActiveContent(c));
        if (subKids.length > 1 || k.combinator !== node.combinator) return `(${sub})`;
      }
      return sub;
    })
    .join(comb);
  return node.not ? `NOT (${inner})` : inner;
}

function signatureOf(node: SearchAstNode): string {
  if (node.kind === "rule") {
    return `r|${node.field}|${node.operator}|${node.value}|${node.value2 ?? ""}`;
  }
  return `g|${node.combinator}|${node.not ? "1" : "0"}|${node.children.map((c) => c.id).join(",")}`;
}

/** Ids of nodes in `next` that are new or whose own signature (incl. group child-id list) changed. */
export function changedNodeIds(prev: SearchGroup, next: SearchGroup): Set<string> {
  const prevSigs = new Map<string, string>();
  const walkPrev = (n: SearchAstNode) => {
    prevSigs.set(n.id, signatureOf(n));
    if (n.kind === "group") n.children.forEach(walkPrev);
  };
  walkPrev(prev);
  const out = new Set<string>();
  const walkNext = (n: SearchAstNode) => {
    if (prevSigs.get(n.id) !== signatureOf(n)) out.add(n.id);
    if (n.kind === "group") n.children.forEach(walkNext);
  };
  walkNext(next);
  return out;
}

export interface TextPart {
  text: string;
  hit: boolean;
}

/** Split `text` around case-insensitive needle matches into plain text/highlight segments. */
export function highlightParts(text: string, needles: string[]): TextPart[] {
  const str = String(text || "");
  if (!str) return [{ text: "", hit: false }];
  const cleanNeedles = Array.from(
    new Set(needles.map((n) => String(n || "").trim().toLowerCase()).filter((n) => n.length >= 1)),
  );
  if (!cleanNeedles.length) return [{ text: str, hit: false }];

  const ranges: Array<[number, number]> = [];
  const hay = str.toLowerCase();
  for (const needle of cleanNeedles) {
    let pos = 0;
    while (pos < hay.length && ranges.length < 120) {
      const idx = hay.indexOf(needle, pos);
      if (idx === -1) break;
      ranges.push([idx, idx + needle.length]);
      pos = idx + Math.max(1, needle.length);
    }
  }
  if (!ranges.length) return [{ text: str, hit: false }];
  ranges.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  const merged: Array<[number, number]> = [[ranges[0][0], ranges[0][1]]];
  for (let i = 1; i < ranges.length; i++) {
    const last = merged[merged.length - 1];
    const cur = ranges[i];
    if (cur[0] <= last[1]) last[1] = Math.max(last[1], cur[1]);
    else merged.push(cur);
  }
  const parts: TextPart[] = [];
  let cursor = 0;
  for (const [s, e] of merged) {
    if (s > cursor) parts.push({ text: str.slice(cursor, s), hit: false });
    parts.push({ text: str.slice(s, e), hit: true });
    cursor = e;
  }
  if (cursor < str.length) parts.push({ text: str.slice(cursor), hit: false });
  return parts;
}

export interface StarterPreset {
  key: string;
  title: string;
  formula: string;
  advancedOnly?: boolean;
  build: () => SearchGroup;
}

export const STARTER_PRESETS: StarterPreset[] = [
  {
    key: "lucian-kfz",
    title: "Lucian NOT (daniel OR viviana) + KFZ/PKW",
    formula: 'title:"Lucian" AND NOT (title:"daniel" OR title:"viviana") AND ("KFZ" OR "PKW")',
    build: () => ({
      kind: "group",
      id: "root",
      combinator: "and",
      not: false,
      children: [
        { kind: "rule", id: "p1", field: "title", operator: "contains", value: "Lucian" },
        {
          kind: "group",
          id: "p2",
          combinator: "or",
          not: true,
          children: [
            { kind: "rule", id: "p2a", field: "any", operator: "contains", value: "daniel" },
            { kind: "rule", id: "p2b", field: "any", operator: "contains", value: "viviana" },
          ],
        },
        {
          kind: "group",
          id: "p3",
          combinator: "or",
          not: false,
          children: [
            { kind: "rule", id: "p3a", field: "any", operator: "contains", value: "KFZ" },
            { kind: "rule", id: "p3b", field: "any", operator: "contains", value: "PKW" },
          ],
        },
      ],
    }),
  },
  {
    key: "tag-dates",
    title: "Tag & date ranges",
    formula: "tag:Versicherung AND doc_date:2026-01-01..2026-12-31",
    build: () => ({
      kind: "group",
      id: "root",
      combinator: "and",
      not: false,
      children: [
        { kind: "rule", id: "t1", field: "tag", operator: "has", value: "Versicherung" },
        {
          kind: "rule",
          id: "t2",
          field: "document_date",
          operator: "between",
          value: "2026-01-01",
          value2: "2026-12-31",
        },
      ],
    }),
  },
  {
    key: "regex-entity",
    title: "Regex in entities (Advanced)",
    formula: "entity:/^(Allianz|Bosch)/ AND (\"2026\" OR tag:Wohnen)",
    advancedOnly: true,
    build: () => ({
      kind: "group",
      id: "root",
      combinator: "and",
      not: false,
      children: [
        { kind: "rule", id: "re1", field: "entity", operator: "regex", value: "^(Allianz|Bosch)" },
        {
          kind: "group",
          id: "re2",
          combinator: "or",
          not: false,
          children: [
            { kind: "rule", id: "re2a", field: "title", operator: "contains", value: "2026" },
            { kind: "rule", id: "re2b", field: "tag", operator: "has", value: "Wohnen" },
          ],
        },
      ],
    }),
  },
];

export interface KgFilterEdge {
  srcId?: string;
  dstId?: string;
  predicate: string;
}

/** Meaningful structural relations shown ON by default (#1128 item 4). */
export const DEFAULT_MEANINGFUL_PREDICATES: readonly string[] = [
  "EMPLOYED_BY",
  "INSURED_BY",
  "BANKS_WITH",
  "CONTRACTS_WITH",
  "RESIDES_IN",
  "REPRESENTED_BY",
];

/** Pure helper: which node ids stay visible after predicate filtering.
 * Keeps endpoints of enabled edges plus explicit anchors (focus / selected / added roots). */
export function computePredicateVisibleNodeIds(
  edgeIds: Array<{ src: string; dst: string; predicate: string }>,
  enabledPredicates: ReadonlySet<string>,
  keepIds: Iterable<string>,
): Set<string> {
  const keep = new Set<string>(keepIds);
  for (const e of edgeIds) {
    if (enabledPredicates.has(e.predicate)) {
      keep.add(e.src);
      keep.add(e.dst);
    }
  }
  return keep;
}

/** Full predicate vocabulary users can enable even before a matching edge is loaded. */
export const ALL_KNOWN_KG_PREDICATES: readonly string[] = [
  "EMPLOYED_BY",
  "INSURED_BY",
  "BANKS_WITH",
  "CUSTOMER_OF",
  "CONTRACTS_WITH",
  "REPRESENTED_BY",
  "RESIDES_IN",
  "MEMBER_OF",
  "LOCATED_IN",
  "HAS_POSTAL_CODE",
  "RELATED_TO",
];

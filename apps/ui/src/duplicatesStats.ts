import type { KgSurnameGroup } from "./api";

export interface FamilyHintSummary {
  groups: number;
  pairs: number;
  people: number;
}

/** Undecided shared-surname hint statistics (excludes server-hidden resolved/dismissed pairs). */
export function summarizeFamilyHints(groups: KgSurnameGroup[]): FamilyHintSummary {
  let withPairs = 0;
  let pairs = 0;
  const people = new Set<string>();
  for (const g of (Array.isArray(groups) ? groups : [])) {
    const hidden = new Set((g.hidden_pairs ?? []).map((p) => [...p].sort().join("|")));
    let groupPairs = 0;
    const members = g.members ?? [];
    for (let i = 0; i < members.length; i++) {
      for (let j = i + 1; j < members.length; j++) {
        const key = [members[i].id, members[j].id].sort().join("|");
        if (!hidden.has(key)) groupPairs += 1;
      }
    }
    if (groupPairs > 0) {
      withPairs += 1;
      pairs += groupPairs;
      for (const m of members) people.add(m.id);
    }
  }
  return { groups: withPairs, pairs, people: people.size };
}

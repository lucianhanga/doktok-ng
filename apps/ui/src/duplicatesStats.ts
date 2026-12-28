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
    const allowed = g.focus_pairs
      ? new Set(g.focus_pairs.map((p) => [...p].sort().join("|")))
      : null;
    let groupPairs = 0;
    const groupPeople = new Set<string>();
    const members = g.members ?? [];
    for (let i = 0; i < members.length; i++) {
      for (let j = i + 1; j < members.length; j++) {
        const key = [members[i].id, members[j].id].sort().join("|");
        if (!hidden.has(key) && (!allowed || allowed.has(key))) {
          groupPairs += 1;
          groupPeople.add(members[i].id);
          groupPeople.add(members[j].id);
        }
      }
    }
    if (groupPairs > 0) {
      withPairs += 1;
      pairs += groupPairs;
      if (allowed) {
        for (const id of groupPeople) people.add(id);
      } else {
        for (const m of members) people.add(m.id);
      }
    }
  }
  return { groups: withPairs, pairs, people: people.size };
}

const LABEL_TITLES = new Set(["dr", "prof", "frau", "herr", "herrn", "mrs", "mr", "ms", "med", "mag", "dipl", "jur", "dent"]);

export function plainLabel(text: string): string {
  return (text || "").replace(/[(),]/g, " ").replace(/\s+/g, " ").trim();
}

function labelPenalty(label: string): number {
  const clean = plainLabel(label);
  let pen = 0;
  for (const w of clean.split(" ").filter(Boolean)) {
    const low = w.replace(/^[-.']+|[-.']+$/g, "").toLowerCase();
    if (LABEL_TITLES.has(low)) pen += 5;
    if (w.replace(/^\.|\.$/g, "").includes(".")) pen += 4;
    if (/\d/.test(w)) pen += 3;
    if (w.length >= 14 && !w.includes("-")) pen += 4;
  }
  return pen;
}

/** Pick the most human-readable label from candidate surfaces, formatted with plain spaces (#1061). */
export function bestPlainDisplayLabel(labels: string[]): string {
  const cands = labels.map(plainLabel).filter(Boolean);
  if (!cands.length) return "";
  cands.sort((a, b) => {
    const pa = labelPenalty(a);
    const pb = labelPenalty(b);
    if (pa !== pb) return pa - pb;
    const wa = a.split(" ").filter(Boolean).length;
    const wb = b.split(" ").filter(Boolean).length;
    if (wa !== wb) return wb - wa;
    return a.toLowerCase().localeCompare(b.toLowerCase());
  });
  return cands[0];
}

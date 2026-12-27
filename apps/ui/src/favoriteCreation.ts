import type { Citation } from "./api";
import { aggregateCitations } from "./DocumentsUsedBar";

export interface SourceRow {
  document_id: string;
  displayTitle: string;
  fullTitle: string;
  bestRelevance: number | null;
  pageStart: number | null;
  cited: boolean;
  indices: number[];
}

const QUESTION_PHRASE_PREFIX =
  /^(?:can you tell me|could you tell me|please tell me|tell me|please|kannst du mir sagen|können sie mir sagen|sag mir bitte|sag mir|sagen sie mir|poți să îmi spui|poti sa imi spui|spune-mi)\b[\s,:]*/i;

const CLAUSE_CUT =
  /\s*(?:,|;|\?)\s*(?:and|or|und|oder|și|si)\s+(?:what|which|when|where|who|how|was|wie|wann|wer|ce|care)\b.*$/i;

const INTERROGATIVES = new Set([
  "when", "where", "what", "who", "whom", "whose", "why", "how", "which",
  "wann", "wo", "woher", "wohin", "warum", "wie", "welche", "welcher", "welches",
  "când", "cand", "unde", "cine", "ce", "cum", "cât", "cat", "cati", "câte", "cate",
]);

const FILLER_TOKENS = new Set([
  "did", "do", "does", "was", "were", "is", "are", "be", "been", "being",
  "have", "has", "had", "can", "could", "will", "would", "should", "shall", "may", "might", "must",
  "the", "a", "an", "of", "in", "on", "at", "to", "for", "from", "by", "with", "about", "as", "into",
  "and", "or", "me", "my", "i", "we", "us", "our", "you", "your", "become", "became",
  "der", "die", "das", "ein", "eine", "einen", "einem", "einer", "eines", "des", "dem", "den",
  "und", "oder", "ist", "sind", "war", "waren", "wurde", "wurden", "werden", "wird", "hat", "hatte", "haben",
  "ai", "al", "ale", "la", "pe", "din", "de", "in", "cu", "pentru", "si", "sau", "este", "sunt", "era", "erau",
  "sa", "să", "devenit", "a", "au", "un", "o",
]);

/** Clean short topic label from a question (N1 — deterministic, no LLM, no domain alias tables). */
export function cleanBucketTitle(question: string): string {
  let s = (question || "").trim().replace(QUESTION_PHRASE_PREFIX, "");
  s = s.replace(CLAUSE_CUT, "");
  // Natural grammatical topic normalization: "became a German citizen" -> "German citizenship"
  s = s.replace(/\b(?:became|become)\s+(?:a|an)\s+([A-Za-zÄÖÜäöü]+)\s+citizen\b/i, "$1 citizenship");
  s = s.replace(/\b(?:wurde)\s+(.+\s+Staatsbürger(?:in)?)\b/i, "$1");
  s = s.replace(/[?？.,;:!()[\]"“”]+/g, " ");

  const rawWords = s.split(/\s+/).map((w) => w.trim()).filter(Boolean);
  const words: string[] = [];
  let leading = true;
  for (const w of rawWords) {
    const lw = w.toLowerCase();
    if (leading && INTERROGATIVES.has(lw)) continue;
    if (FILLER_TOKENS.has(lw)) continue;
    leading = false;
    words.push(w);
  }

  let out = words.slice(0, 7).join(" ").trim();
  if (out.length > 56) {
    const cut = out.slice(0, 53);
    const lastSpace = cut.lastIndexOf(" ");
    out = (lastSpace > 20 ? cut.slice(0, lastSpace) : cut).trim() + "…";
  }
  if (!out) return "Saved answer documents";
  return out.charAt(0).toUpperCase() + out.slice(1);
}

/** Full answer text cleaned of markdown bold markers for bucket description (#1109). */
export function plainAnswerForDescription(answer: string): string {
  return (answer || "").replace(/\*\*/g, "").trim();
}

/** Aggregate citations per document with explicit answer-citation relevance flag. */
export function aggregateSourceRows(citations: Citation[], answer: string): SourceRow[] {
  const base = aggregateCitations(citations);
  const ans = answer || "";
  return base.map((row) => {
    const cs = citations.filter((c) => c.document_id === row.document_id);
    const indices = cs.map((c) => c.index).filter((n) => typeof n === "number" && n > 0);
    const citedByFlag = cs.some((c) => c.cited === true);
    const citedByMarker = indices.some((n) => ans.includes(`[${n}]`));
    return {
      document_id: row.document_id,
      displayTitle: row.displayTitle,
      fullTitle: row.fullTitle,
      bestRelevance: row.bestRelevance,
      pageStart: row.pageStart,
      cited: citedByFlag || citedByMarker,
      indices,
    };
  });
}

/** Default pre-selected document ids: cited documents, or top-3 by relevance when none cited. */
export function defaultKeepDocIds(rows: SourceRow[]): string[] {
  const citedIds = rows.filter((r) => r.cited).map((r) => r.document_id);
  if (citedIds.length) return citedIds;
  return rows.slice(0, Math.min(3, rows.length)).map((r) => r.document_id);
}

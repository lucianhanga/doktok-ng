import { describe, expect, test } from "vitest";

import type { Citation } from "./api";
import {
  aggregateSourceRows,
  cleanBucketTitle,
  defaultKeepDocIds,
  plainAnswerForDescription,
} from "./favoriteCreation";

describe("cleanBucketTitle (N1 clean topic label)", () => {
  test("English compound question becomes clean topic phrase", () => {
    expect(
      cleanBucketTitle("When did Viviana Cotirlea become a German citizen, and what document proves it?"),
    ).toBe("Viviana Cotirlea German citizenship");
  });

  test("German interrogative and auxiliaries stripped", () => {
    expect(cleanBucketTitle("Wann wurde Viviana Cotirlea deutscher Staatsbürger?")).toBe(
      "Viviana Cotirlea deutscher Staatsbürger",
    );
  });

  test("Romanian interrogative stripped and fallback never empty", () => {
    expect(cleanBucketTitle("Când a devenit Viviana cetățean german?")).toBe("Viviana cetățean german");
    expect(cleanBucketTitle("What is?")).toBeTruthy();
    expect(cleanBucketTitle("")).toBe("Saved answer documents");
  });

  test("long label capped cleanly", () => {
    const long = cleanBucketTitle(
      "What is the complete documentation and verification procedure for residence permits in Munich Bavaria Germany?",
    );
    expect(long.length).toBeLessThanOrEqual(56);
  });
});

test("plainAnswerForDescription strips markdown bold and trims", () => {
  expect(plainAnswerForDescription("  It was **14 March 2019** [1].  ")).toBe("It was 14 March 2019 [1].");
});

function cit(index: number, doc: string, rel: number, cited?: boolean): Citation {
  return {
    index,
    document_id: doc,
    chunk_id: `${doc}-${index}`,
    original_filename: `${doc}.pdf`,
    snippet: `Snippet for ${doc}`,
    relevance: rel,
    ...(cited === undefined ? {} : { cited }),
  };
}

test("aggregateSourceRows and defaultKeepDocIds prefer cited flag plus [n] markers", () => {
  const cs = [
    cit(1, "d1", 0.94, true),
    cit(2, "d2", 0.89, false), // cited false flag but [2] explicitly in answer -> cited
    cit(3, "d3", 0.58, false), // uncited, no marker
    cit(4, "d4", 0.73, false), // retrieved context only
  ];
  const rows = aggregateSourceRows(cs, "Citizen on 2019 [1] confirmed by [2].");
  const d3 = rows.find((r) => r.document_id === "d3");
  expect(d3?.cited).toBe(false);
  expect(defaultKeepDocIds(rows)).toEqual(["d1", "d2"]);
});

test("defaultKeepDocIds falls back to top-3 by relevance when nothing cited", () => {
  const cs = [cit(1, "a", 0.9, false), cit(2, "b", 0.8, false), cit(3, "c", 0.7, false), cit(4, "d", 0.6, false)];
  const rows = aggregateSourceRows(cs, "Answer without citation brackets");
  expect(defaultKeepDocIds(rows)).toEqual(["a", "b", "c"]);
});

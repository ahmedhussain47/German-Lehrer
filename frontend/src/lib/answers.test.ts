import { describe, expect, it } from "vitest";
import cases from "../../../tests/fixtures/answer_cases.json";
import { checkPairs, checkTokens, checkTyped, expandUmlauts, fold, levenshtein } from "./answers";

// The same vectors run in pytest (tests/test_lessons.py) against the Python engine.
describe("shared answer vectors", () => {
  it.each(cases.typed)("typed %#: $answer", (c) => {
    const verdict = checkTyped(c.answer, c.accepted, c.article);
    expect([verdict.correct, verdict.rating]).toEqual([c.correct, c.rating]);
  });
  it.each(cases.tokens)("tokens %#", (c) => {
    expect(checkTokens(c.tiles, c.target)).toBe(c.correct);
  });
  it.each(cases.pairs)("pairs %#", (c) => {
    expect(checkPairs(c.attempts, c.pairs as Record<string, string>)).toEqual(c.result);
  });
});

describe("helpers", () => {
  it("folds punctuation, case and spaces like the server", () => {
    expect(fold("  „Die   Lösung!“ ")).toBe("die lösung");
  });
  it("spells umlauts out", () => {
    expect(expandUmlauts("Größe")).toBe("groesse");
  });
  it("measures typos", () => {
    expect(levenshtein("entscheidung", "entscheidunk")).toBe(1);
    expect(levenshtein("", "abc")).toBe(3);
  });
  it("accepts umlaut alternatives and small typos", () => {
    expect(checkTyped("Pruefung", ["prüfung"], "die").correct).toBe(true);
    expect(checkTyped("Prüfunk", ["prüfung"], "die")).toEqual({ correct: true, rating: "hard" });
    expect(checkTyped("Haus", ["maus"], "die").correct).toBe(false); // short words: no typo slack
  });
});

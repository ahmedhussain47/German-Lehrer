// Instant answer checking in the browser. Mirrors deutsch_lehrer.learning.engine
// (check_typed / check_tokens / check_pairs); both sides run the shared vectors in
// tests/fixtures/answer_cases.json. The server re-grades every answer and wins.

const PUNCTUATION = /[.!?,;:"'„“”»«()]/g;
const UMLAUTS: Record<string, string> = { "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss" };

export function fold(text: string): string {
  return text
    .normalize("NFC")
    .trim()
    .toLowerCase()
    .replace(PUNCTUATION, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function expandUmlauts(text: string): string {
  return fold(text).replace(/[äöüß]/g, (c) => UMLAUTS[c]);
}

export function levenshtein(a: string, b: string): number {
  if (a === b) return 0;
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      cur.push(Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1)));
    }
    prev = cur;
  }
  return prev[b.length];
}

export type Rating = "good" | "hard" | "again";

export interface TypedVerdict {
  correct: boolean;
  rating: Rating;
}

const ARTICLES = new Set(["der", "die", "das"]);

export function checkTyped(answer: string, accepted: string[], article: string | null): TypedVerdict {
  const given = fold(answer);
  const words = given.split(" ").filter(Boolean);
  const articleGiven = words.length && ARTICLES.has(words[0]) ? words[0] : null;
  const bare = articleGiven && words.length > 1 ? words.slice(1).join(" ") : given;
  const expanded = new Set(accepted.map(expandUmlauts));
  let correct = false;
  let rating: Rating = "again";
  if (accepted.includes(given) || accepted.includes(bare)) {
    correct = true;
    rating = "good";
  } else if (expanded.has(expandUmlauts(given)) || expanded.has(expandUmlauts(bare))) {
    correct = true;
    rating = "good";
  } else {
    const best = Math.min(99, ...[...expanded].map((a) => levenshtein(expandUmlauts(bare), a)));
    const targetLen = Math.max(0, ...accepted.map((a) => a.length));
    if (best === 1 && targetLen >= 6) {
      correct = true;
      rating = "hard";
    }
  }
  if (correct && articleGiven && article && articleGiven !== article) {
    correct = false;
    rating = "hard";
  }
  return { correct, rating };
}

export function checkTokens(tiles: string[], target: string[]): boolean {
  return tiles.length === target.length && tiles.every((t, i) => expandUmlauts(t) === expandUmlauts(target[i]));
}

/** [correct, wrong taps], or null when the attempts are not a finished game. */
export function checkPairs(attempts: string[][], pairs: Record<string, string>): [boolean, number] | null {
  const matched = new Set<string>();
  let mistakes = 0;
  for (const attempt of attempts) {
    if (attempt.length !== 2) return null;
    const [left, right] = attempt;
    if (!(left in pairs) || matched.has(left)) return null;
    if (pairs[left] === right) matched.add(left);
    else mistakes += 1;
    if (mistakes > 20) return null;
  }
  if (matched.size !== Object.keys(pairs).length) return null;
  return [mistakes <= 1, mistakes];
}

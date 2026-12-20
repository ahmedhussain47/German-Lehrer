import { useState } from "react";
import { haptic } from "../../lib/telegram";
import { Feedbacking, type Answer, type ExerciseProps } from "./common";

/** Tap a German word and its meaning. Each tap pair gets instant feedback; the
 *  finished game (all attempts) is submitted automatically. */
export function PairsExercise({ item, locked, onComplete }: ExerciseProps & { onComplete: (a: Answer) => void }) {
  const pairs = item.check?.pairs ?? {};
  const [left, setLeft] = useState<string | null>(null);
  const [right, setRight] = useState<string | null>(null);
  const [matched, setMatched] = useState<Set<string>>(new Set());
  const [attempts, setAttempts] = useState<string[][]>([]);
  const [wrong, setWrong] = useState<{ ids: string[]; n: number } | null>(null);

  const tryPair = (l: string, r: string) => {
    const next = [...attempts, [l, r]];
    setAttempts(next);
    setLeft(null);
    setRight(null);
    if (pairs[l] === r) {
      const done = new Set(matched).add(l);
      setMatched(done);
      haptic("success");
      if (done.size === Object.keys(pairs).length) onComplete({ attempts: next });
    } else {
      setWrong({ ids: [l, r], n: (wrong?.n ?? 0) + 1 });
      haptic("error");
    }
  };

  const pick = (side: "l" | "r", id: string) => {
    if (locked) return;
    haptic("select");
    if (side === "l") {
      if (right) tryPair(id, right);
      else setLeft(left === id ? null : id);
    } else if (left) {
      tryPair(left, id);
    } else {
      setRight(right === id ? null : id);
    }
  };

  const matchedRight = new Set([...matched].map((l) => pairs[l]));
  const column = (side: "l" | "r", entries: { id: string; text: string }[]) =>
    entries.map((entry) => {
      const isMatched = side === "l" ? matched.has(entry.id) : matchedRight.has(entry.id);
      const isActive = side === "l" ? left === entry.id : right === entry.id;
      const isWrong = wrong?.ids.includes(entry.id) ?? false;
      return (
        <Feedbacking
          as="button"
          type="button"
          key={`${entry.id}-${isWrong ? wrong?.n : 0}`}
          feedback={isWrong ? "shake" : null}
          className={`pair ${isMatched ? "is-matched" : ""} ${isActive ? "is-selected" : ""}`}
          disabled={locked || isMatched}
          aria-pressed={isActive}
          onClick={() => pick(side, entry.id)}
        >
          {entry.text}
        </Feedbacking>
      );
    });

  return (
    <div className="pairs">
      <div className="pairs-col">{column("l", item.left ?? [])}</div>
      <div className="pairs-col">{column("r", item.right ?? [])}</div>
    </div>
  );
}

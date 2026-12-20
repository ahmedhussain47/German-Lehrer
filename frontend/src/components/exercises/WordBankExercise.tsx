import { LayoutGroup, motion } from "motion/react";
import { useState } from "react";
import { haptic } from "../../lib/telegram";
import { useAnimations } from "../../lib/ui";
import { Feedbacking, type ExerciseProps } from "./common";

/** Tap tiles to build the sentence; tap a placed tile to put it back. */
export function WordBankExercise({ item, locked, verdict, onAnswer }: ExerciseProps) {
  const tiles = item.tiles ?? [];
  const [placed, setPlaced] = useState<number[]>([]);
  const animate = useAnimations();
  const transition = animate ? { type: "spring" as const, stiffness: 500, damping: 36 } : { duration: 0 };

  const commit = (next: number[]) => {
    setPlaced(next);
    haptic("light");
    onAnswer(next.length ? { tiles: next.map((i) => tiles[i]) } : null);
  };

  const feedback = locked && verdict !== null ? (verdict ? "pop" : "shake") : null;
  return (
    <LayoutGroup id={item.id}>
      <Feedbacking feedback={feedback}
        className={`bank-answer ${locked && verdict !== null ? (verdict ? "is-correct" : "is-wrong") : ""}`}
        aria-label="Dein Satz">
        {placed.length === 0 && <span className="bank-placeholder">Tippe die Wörter in der richtigen Reihenfolge</span>}
        {placed.map((i) => (
          <motion.button layout layoutId={`${item.id}-t${i}`} transition={transition} key={i} type="button"
            className="tile tile-placed" disabled={locked} onClick={() => commit(placed.filter((p) => p !== i))}>
            {tiles[i]}
          </motion.button>
        ))}
      </Feedbacking>
      <div className="bank" aria-label="Wörter">
        {tiles.map((tile, i) =>
          placed.includes(i) ? (
            <span key={i} className="tile tile-ghost" aria-hidden>{tile}</span>
          ) : (
            <motion.button layout layoutId={`${item.id}-t${i}`} transition={transition} key={i} type="button"
              className="tile" disabled={locked} onClick={() => commit([...placed, i])}>
              {tile}
            </motion.button>
          ),
        )}
      </div>
    </LayoutGroup>
  );
}

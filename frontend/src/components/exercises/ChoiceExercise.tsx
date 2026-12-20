import { useState } from "react";
import { haptic } from "../../lib/telegram";
import { Feedbacking, type ExerciseProps } from "./common";

export function ChoiceExercise({ item, locked, verdict, onAnswer }: ExerciseProps) {
  const [selected, setSelected] = useState<number | null>(null);
  const answer = item.check?.answer;
  const articles = item.type === "article";
  return (
    <div className={`choices ${articles ? "choices-row" : ""}`} role="radiogroup" aria-label="Antworten">
      {(item.options ?? []).map((option, i) => {
        const isSelected = selected === i;
        let state = "";
        let feedback: "pop" | "shake" | null = null;
        if (locked && verdict !== null) {
          if (isSelected) {
            state = verdict ? "is-correct" : "is-wrong";
            feedback = verdict ? "pop" : "shake";
          } else if (!verdict && i === answer) {
            state = "is-answer";
          }
        } else if (isSelected) {
          state = "is-selected";
        }
        return (
          <Feedbacking
            key={`${item.id}-${i}`}
            as="button"
            feedback={feedback}
            type="button"
            role="radio"
            aria-checked={isSelected}
            className={`choice ${state}`}
            disabled={locked}
            onClick={() => {
              setSelected(i);
              haptic("select");
              onAnswer({ choice: i });
            }}
          >
            {!articles && <span className="choice-key">{i + 1}</span>}
            <span className="choice-text">{option}</span>
          </Feedbacking>
        );
      })}
    </div>
  );
}

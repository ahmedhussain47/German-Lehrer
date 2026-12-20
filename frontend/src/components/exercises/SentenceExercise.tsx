import { useState } from "react";
import type { ExerciseProps } from "./common";

export function SentenceExercise({ item, locked, onAnswer }: ExerciseProps) {
  const [text, setText] = useState("");
  return (
    <div className="sentence">
      <textarea
        value={text}
        disabled={locked}
        rows={3}
        maxLength={400}
        placeholder="Dein Satz auf Deutsch …"
        aria-label="Dein Satz"
        onChange={(e) => {
          setText(e.target.value);
          onAnswer(e.target.value.trim().length >= 3 ? { text: e.target.value } : null);
        }}
      />
      {item.hint && <p className="hint">{item.hint}</p>}
      <p className="hint subtle">Die KI korrigiert deinen Satz (zählt zum Tageslimit).</p>
    </div>
  );
}

import { useEffect, useRef, useState } from "react";
import { Feedbacking, type ExerciseProps } from "./common";

const SPECIAL = ["ä", "ö", "ü", "ß"];

export function TypedExercise({ item, locked, verdict, onAnswer, onSubmit }: ExerciseProps) {
  const [text, setText] = useState("");
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    input.current?.focus({ preventScroll: true });
  }, [item.id]);

  const update = (value: string) => {
    setText(value);
    onAnswer(value.trim() ? { text: value } : null);
  };

  const feedback = locked && verdict !== null ? (verdict ? "pop" : "shake") : null;
  return (
    <div className="typed">
      <Feedbacking feedback={feedback}
        className={`typed-field ${locked && verdict !== null ? (verdict ? "is-correct" : "is-wrong") : ""}`}>
        <input
          ref={input}
          value={text}
          disabled={locked}
          onChange={(e) => update(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && text.trim()) onSubmit?.();
          }}
          placeholder={item.check?.article ? `${item.check.article} …` : "Auf Deutsch …"}
          aria-label="Deine Antwort"
          autoCapitalize="off"
          autoCorrect="off"
          autoComplete="off"
          spellCheck={false}
          enterKeyHint="done"
        />
      </Feedbacking>
      <div className="umlaut-keys" aria-label="Sonderzeichen">
        {SPECIAL.map((c) => (
          <button key={c} type="button" className="key" disabled={locked}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => {
              update(text + c);
              input.current?.focus({ preventScroll: true });
            }}>
            {c}
          </button>
        ))}
      </div>
      {item.hint && !locked && <p className="hint">Tipp: {item.hint}</p>}
    </div>
  );
}

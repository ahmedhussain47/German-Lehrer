import { AnimatePresence, motion } from "motion/react";
import { useState } from "react";
import type { RevealedExercise } from "../types";
import { haptic } from "../telegram";

interface FlashcardFaceProps {
  question: string;
  revealed: RevealedExercise | null;
  onReveal: () => void;
  busy: boolean;
}

export function speakGerman(text: string): void {
  if (!("speechSynthesis" in window) || !("SpeechSynthesisUtterance" in window)) {
    return;
  }
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "de-DE";
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}

export function FlashcardFace({
  question,
  revealed,
  onReveal,
  busy,
}: FlashcardFaceProps) {
  const [flipped, setFlipped] = useState(Boolean(revealed));

  const reveal = () => {
    if (busy) return;
    haptic("light");
    onReveal();
    setFlipped(true);
  };

  return (
    <div className="flip-stage" aria-live="polite">
      <AnimatePresence mode="wait">
        {!flipped || !revealed ? (
          <motion.div
            className="flash-face flash-front"
            key="front"
            initial={{ opacity: 0, rotateY: -10, scale: 0.97 }}
            animate={{ opacity: 1, rotateY: 0, scale: 1 }}
            exit={{ opacity: 0, rotateY: 10, scale: 0.97 }}
            transition={{ duration: 0.28 }}
          >
            <span className="eyebrow">PROMPT</span>
            <p className="flash-question">{question}</p>
            <button className="button button-lime" disabled={busy} onClick={reveal}>
              {busy ? "Opening…" : "Reveal the other side"}
            </button>
          </motion.div>
        ) : (
          <motion.div
            className="flash-face flash-back"
            key="back"
            initial={{ opacity: 0, rotateY: 10, scale: 0.97 }}
            animate={{ opacity: 1, rotateY: 0, scale: 1 }}
            exit={{ opacity: 0, rotateY: -10, scale: 0.97 }}
            transition={{ duration: 0.28 }}
          >
            <span className="eyebrow">ANSWER · {revealed.topic}</span>
            <h3 className="flash-answer">
              {revealed.article ? `${revealed.article} ` : ""}
              {revealed.correct_answer}
            </h3>
            {revealed.english_translation && (
              <p className="translation">{revealed.english_translation}</p>
            )}
            {revealed.plural && (
              <p className="detail-line">
                <strong>Plural</strong> {revealed.plural}
              </p>
            )}
            <div className="example-block">
              <p>{revealed.german_example_sentence}</p>
              <p className="muted">{revealed.english_example_translation}</p>
            </div>
            {revealed.grammatical_details.length > 0 && (
              <DetailList label="Grammar" items={revealed.grammatical_details} />
            )}
            {revealed.synonyms.length > 0 && (
              <DetailList label="Synonyms" items={revealed.synonyms} />
            )}
            {revealed.collocations.length > 0 && (
              <DetailList label="Collocations" items={revealed.collocations} />
            )}
            <p className="explanation-copy">{revealed.explanation}</p>
            {revealed.pronunciation && (
              <button
                className="button button-quiet pronunciation-button"
                onClick={() => speakGerman(revealed.pronunciation ?? "")}
              >
                <span aria-hidden="true">◖</span> Hear pronunciation
              </button>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function DetailList({ label, items }: { label: string; items: string[] }) {
  return (
    <div className="detail-group">
      <span className="detail-label">{label}</span>
      <ul>
        {items.map((item, index) => (
          <li key={`${label}-${index}`}>{item}</li>
        ))}
      </ul>
    </div>
  );
}
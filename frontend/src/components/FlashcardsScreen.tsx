import { useState, useEffect } from "react";
import { haptic } from "../telegram";
import type { ActivityResponse, ReviewRating } from "../types";

import { FlashcardFace, speakGerman } from "../components/FlashcardFace";

interface FlashcardsScreenProps {
  activity: ActivityResponse | null;
  busy: boolean;
  onReveal: () => void;
  onNext: () => void;
  onRate: (rating: ReviewRating) => void;
}

export function FlashcardsScreen({
  activity,
  busy,
  onReveal,
  onNext,
  onRate,
}: FlashcardsScreenProps) {
  const [flipped, setFlipped] = useState(false);
  const [ratingGiven, setRatingGiven] = useState<ReviewRating | null>(null);
  const [showRatingPanel, setShowRatingPanel] = useState(false);

  // Auto-reveal after a brief delay when activity starts
  useEffect(() => {
    const timeoutId = setTimeout(() => {
      setFlipped(true);
    }, 1500);
    return () => clearTimeout(timeoutId);
  }, [activity]);

  const handleReveal = () => {
    haptic("light");
    onReveal();
    setFlipped(true);
  };

  const handleRating = (rating: ReviewRating) => {
    haptic(rating === "easy" ? "success" : "medium");
    onRate(rating);
    setRatingGiven(rating);
    setShowRatingPanel(false);
  };

  if (!activity?.activity_id) {
    return (
      <div className="screen-stack">
        <section className="welcome-row">
          <div>
            <span className="eyebrow">SMART FLASHCARDS</span>
            <h1>Vokabeln lernen</h1>
            <p>Your personalized vocabulary practice</p>
          </div>
        </section>
        <div className="daily-card">
          <p>Keine aktiven Flashcards vorhanden</p>
          <button className="button button-dark" onClick={onNext} disabled={busy}>
            Neue Vokabeln entdecken
          </button>
        </div>
      </div>
    );
  }

  // Get the exercise and revealed exercise from activity
  const exercise = activity?.exercise;
  const revealed = activity?.revealed_exercise;

  return (
    <div className="screen-stack">
      <section className="welcome-row">
        <div>
          <span className="eyebrow">SMART FLASHCARDS</span>
          <h1>Vokabeln lernen</h1>
          <p>Ihr persönliches Vokabeln-Training</p>
        </div>
      </section>

      <div className="flash-card-container">
        {exercise && (
          <FlashcardFace
            question={exercise.question}
            revealed={revealed}
            onReveal={handleReveal}
            busy={busy}
          />
        )}

        {revealed && !flipped && (
          <div className="flash-card-front">
            <span className="eyebrow">PROMPT</span>
            <p className="flash-question">{exercise?.question || ""}</p>
            <button className="button button-lime" disabled={busy} onClick={handleReveal}>
              {busy ? "Opening…" : "Reveal the other side"}
            </button>
          </div>
        )}

        {revealed && flipped && (
          <div className="flash-card-back">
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
          </div>
        )}

        {ratingGiven && showRatingPanel && (
          <div className="rating-panel">
            <p>Wie hat dir die Karte gefallen?</p>
            <div className="rating-buttons">
              <button
                className={`button button-primary ${ratingGiven === "again" ? "active" : ""}`}
                onClick={() => handleRating("again")}
              >
                Wiederholen
              </button>
              <button
                className={`button button-primary ${ratingGiven === "hard" ? "active" : ""}`}
                onClick={() => handleRating("hard")}
              >
                Schwer
              </button>
              <button
                className={`button button-primary ${ratingGiven === "good" ? "active" : ""}`}
                onClick={() => handleRating("good")}
              >
                Gut
              </button>
              <button
                className={`button button-primary ${ratingGiven === "easy" ? "active" : ""}`}
                onClick={() => handleRating("easy")}
              >
                Leicht
              </button>
            </div>
          </div>
        )}

        {!ratingGiven && revealed && flipped && (
          <div className="bottom-actions">
            <button
              className="button button-primary"
              onClick={() => setShowRatingPanel(true)}
              disabled={busy}
            >
              Bewertung geben
            </button>
            <button
              className="button button-secondary"
              onClick={onNext}
              disabled={busy}
            >
              Nächste
            </button>
          </div>
        )}
      </div>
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
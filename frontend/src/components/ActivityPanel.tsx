import { motion } from "motion/react";
import { useState } from "react";
import type {
  ActivityResponse,
  ExerciseCard,
  ReviewRating,
} from "../types";
import { haptic } from "../telegram";
import { FlashcardFace } from "./FlashcardFace";

const ratings: Array<{ value: ReviewRating; label: string; tone: string }> = [
  { value: "again", label: "Again", tone: "rating-again" },
  { value: "hard", label: "Hard", tone: "rating-hard" },
  { value: "good", label: "Good", tone: "rating-good" },
  { value: "easy", label: "Easy", tone: "rating-easy" },
];

interface ActivityPanelProps {
  activity: ActivityResponse;
  busy: boolean;
  onReveal: () => void;
  onAnswer: (answer: string) => void;
  onRate: (rating: ReviewRating) => void;
  onNext: () => void;
}

export function ActivityPanel({
  activity,
  busy,
  onReveal,
  onAnswer,
  onRate,
  onNext,
}: ActivityPanelProps) {
  const [answer, setAnswer] = useState("");
  const [choice, setChoice] = useState("");
  const [selectedTokens, setSelectedTokens] = useState<Array<{ id: number; text: string }>>([]);
  const exercise = activity.exercise;
  const evaluation = activity.evaluation;
  const canRate = activity.state === "revealed" || activity.state === "evaluated";

  if (!exercise || activity.action !== "exercise") {
    return (
      <section className="empty-panel">
        <span className="empty-orbit" aria-hidden="true">✳</span>
        <p>{activity.message}</p>
        <button className="button button-dark" onClick={onNext} disabled={busy}>
          Find my next activity
        </button>
      </section>
    );
  }

  const submitAnswer = () => {
    const response = exercise.exercise_type === "multiple_choice" ? choice : answer;
    if (!response.trim() || busy) return;
    haptic("medium");
    onAnswer(response.trim());
  };

  const isGraded = activity.mode === "graded_recall";
  const isSentenceBuilder = exercise.exercise_type === "sentence_builder";
  const hasSentenceBank = exercise.sentence_builder_tokens.length > 0;
  const composedSentence = selectedTokens.map((token) => token.text).join(" ");
  const canSubmit = exercise.exercise_type === "multiple_choice"
    ? Boolean(choice)
    : isSentenceBuilder && hasSentenceBank
      ? Boolean(composedSentence.trim())
      : Boolean(answer.trim());

  return (
    <motion.section
      className="activity-card"
      initial={{ opacity: 0, y: 14 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.25 }}
    >
      <div className="activity-meta">
        <span className="pill pill-green">{exercise.cefr_level}</span>
        <span className="activity-topic">{exercise.topic}</span>
        <span className="pill pill-outline">{formatExerciseType(exercise)}</span>
      </div>

      {activity.mode === "flashcard_reveal" ? (
        <FlashcardFace
          question={exercise.question}
          revealed={activity.revealed_exercise}
          onReveal={onReveal}
          busy={busy}
        />
      ) : (
        <>
          <h2 className="exercise-question">{exercise.question}</h2>
          {exercise.exercise_type === "multiple_choice" ? (
            <div className="choice-list" role="group" aria-label="Answer choices">
              {exercise.multiple_choice_options.map((option) => (
                <button
                  className={`choice-button ${choice === option ? "is-selected" : ""}`}
                  key={option}
                  onClick={() => {
                    setChoice(option);
                    haptic("light");
                  }}
                  disabled={Boolean(evaluation)}
                >
                  <span className="choice-dot" aria-hidden="true" />
                  {option}
                </button>
              ))}
            </div>
          ) : isSentenceBuilder && hasSentenceBank ? (
            <SentenceBuilder
              tokens={exercise.sentence_builder_tokens}
              selected={selectedTokens}
              disabled={Boolean(evaluation)}
              onChange={setSelectedTokens}
            />
          ) : (
            <label className="answer-field">
              <span>Your answer</span>
              <textarea
                value={answer}
                onChange={(event) => setAnswer(event.target.value)}
                placeholder={exercise.exercise_type === "fill_in_the_blank"
                  ? "Complete the sentence…"
                  : "Write your answer in German or English…"}
                rows={3}
                disabled={Boolean(evaluation)}
              />
            </label>
          )}
          {!evaluation && (
            <button
              className="button button-dark answer-submit"
              onClick={() => {
                if (isSentenceBuilder && hasSentenceBank) {
                  onAnswer(composedSentence);
                  return;
                }
                submitAnswer();
              }}
              disabled={!canSubmit || busy}
            >
              {busy ? "Checking…" : "Check answer"}
              <span aria-hidden="true">↗</span>
            </button>
          )}
        </>
      )}

      {evaluation && (
        <motion.div
          className={`feedback-card ${evaluation.score >= 0.8 ? "feedback-correct" : "feedback-review"}`}
          role="status"
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
        >
          <div className="feedback-heading">
            <span aria-hidden="true">{evaluation.score >= 0.8 ? "✦" : "↗"}</span>
            <strong>{evaluation.score >= 0.8 ? "Sehr gut!" : "Let’s learn from this"}</strong>
            <span className="score-chip">{Math.round(evaluation.score * 100)}%</span>
          </div>
          <p>{evaluation.message}</p>
          <div className="correction">
            <span>Refined answer</span>
            <strong>{evaluation.correction}</strong>
          </div>
          {isGraded && <p className="your-answer">You wrote: {evaluation.learner_answer}</p>}
        </motion.div>
      )}

      {activity.mode === "flashcard_reveal" && canRate && (
        <p className="rate-prompt">How well did you know this card?</p>
      )}
      {(canRate && (activity.mode === "flashcard_reveal" || evaluation)) && (
        <div className="rating-row" aria-label="Rate your recall">
          {ratings.map((rating) => (
            <button
              className={`rating-button ${rating.tone}`}
              key={rating.value}
              onClick={() => onRate(rating.value)}
              disabled={busy || activity.state === "rated"}
            >
              {rating.label}
            </button>
          ))}
        </div>
      )}
      {activity.state === "rated" && (
        <div className="rated-state">
          <span>✓</span> Review saved to your learning history.
          <button className="button button-lime" onClick={onNext} disabled={busy}>
            Next
          </button>
        </div>
      )}
    </motion.section>
  );
}

function SentenceBuilder({
  tokens,
  selected,
  disabled,
  onChange,
}: {
  tokens: string[];
  selected: Array<{ id: number; text: string }>;
  disabled: boolean;
  onChange: (tokens: Array<{ id: number; text: string }>) => void;
}) {
  const used = new Set(selected.map((token) => token.id));
  return (
    <div className="sentence-builder">
      <div className="sentence-drop-zone" aria-label="Your sentence">
        {selected.length ? (
          selected.map((token) => (
            <button
              className="sentence-token selected-token"
              key={token.id}
              onClick={() => onChange(selected.filter((item) => item.id !== token.id))}
              disabled={disabled}
              aria-label={`Remove ${token.text}`}
            >
              {token.text}
            </button>
          ))
        ) : (
          <span className="muted">Build your sentence here</span>
        )}
      </div>
      <div className="token-bank" aria-label="Word bank">
        {tokens.map((token, index) => (
          <button
            className="sentence-token"
            key={`${index}-${token}`}
            disabled={used.has(index) || disabled}
            onClick={() => onChange([...selected, { id: index, text: token }])}
          >
            {token}
          </button>
        ))}
      </div>
      {selected.length > 0 && !disabled && (
        <button className="text-button" onClick={() => onChange([])}>
          Clear sentence
        </button>
      )}
    </div>
  );
}

function formatExerciseType(exercise: ExerciseCard): string {
  const labels: Record<ExerciseCard["exercise_type"], string> = {
    german_to_english: "DE → EN",
    english_to_german: "EN → DE",
    fill_in_the_blank: "CLOZE",
    multiple_choice: "QUIZ",
    open_ended: "OPEN RESPONSE",
    sentence_builder: "WORD ORDER",
  };
  return labels[exercise.exercise_type];
}

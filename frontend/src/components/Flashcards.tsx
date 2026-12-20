import {
  AnimatePresence,
  animate as animateValue,
  motion,
  useIsPresent,
  useMotionValue,
  useTransform,
} from "motion/react";
import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import type { Card } from "../lib/api";
import { flingTarget, RATING_LABEL, swipeRating, type FsrsRating } from "../lib/swipe";
import { haptic } from "../lib/telegram";
import { useAnimations } from "../lib/ui";
import { ArticleTag } from "./IntroCard";

export const UNDO_MS = 6000;
const RATINGS: FsrsRating[] = ["again", "hard", "good", "easy"];

interface SwipeCardProps {
  card: Card;
  onRate: (rating: FsrsRating) => void;
  onFlip?: (toBack: boolean) => void;
}

/** The top card: follows the finger, tilts, hints its rating, flips on tap. */
export function SwipeCard({ card, onRate, onFlip }: SwipeCardProps) {
  const animate = useAnimations();
  const x = useMotionValue(0);
  const y = useMotionValue(0);
  const rotate = useTransform(x, [-260, 260], [-14, 14]);
  const tintLeft = useTransform(x, [-140, -20], [0.55, 0]);
  const tintRight = useTransform(x, [20, 140], [0, 0.55]);
  const tintUp = useTransform(y, [-140, -20], [0.55, 0]);
  const [hint, setHint] = useState<FsrsRating | null>(null);
  const [flipped, setFlipped] = useState(false);
  const start = useRef<{ x: number; y: number } | null>(null);
  const hintRef = useRef<FsrsRating | null>(null);
  const done = useRef(false);
  const present = useIsPresent(); // false while flying out: no more input

  const reset = () => {
    hintRef.current = null;
    setHint(null);
    if (animate) {
      animateValue(x, 0, { type: "spring", stiffness: 520, damping: 30 });
      animateValue(y, 0, { type: "spring", stiffness: 520, damping: 30 });
    } else {
      x.set(0);
      y.set(0);
    }
  };

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (done.current || !present) return;
    start.current = { x: e.clientX, y: e.clientY };
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!start.current) return;
    const dx = e.clientX - start.current.x;
    const dy = e.clientY - start.current.y;
    x.set(dx);
    y.set(dy);
    const rating = swipeRating(dx, dy);
    if (rating !== hintRef.current) {
      if (rating) haptic("select"); // crossing the threshold
      hintRef.current = rating;
      setHint(rating);
    }
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!start.current) return;
    const dx = e.clientX - start.current.x;
    const dy = e.clientY - start.current.y;
    start.current = null;
    if (Math.hypot(dx, dy) < 8) {
      x.set(0);
      y.set(0);
      const next = !flipped;
      setFlipped(next);
      onFlip?.(next);
      return;
    }
    const rating = swipeRating(dx, dy);
    if (rating) {
      done.current = true;
      haptic("medium"); // release past the threshold
      onRate(rating);
    } else {
      reset(); // released too early: spring back
    }
  };

  return (
    <motion.div
      className={`flashcard ${hint ? `hint-${hint}` : ""}`}
      style={{ x, y, rotate, pointerEvents: present ? "auto" : "none" }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => {
        start.current = null;
        reset();
      }}
      data-testid={present ? "swipe-card" : undefined}
      role="button"
      aria-label={`${card.headword}. Tippen zum Umdrehen, wischen zum Bewerten.`}
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === " " || e.key === "Enter") {
          e.preventDefault();
          setFlipped(!flipped);
          onFlip?.(!flipped);
        }
      }}
    >
      <motion.div
        className="flashcard-inner"
        initial={false}
        animate={{ rotateY: flipped ? 180 : 0 }}
        transition={animate ? { type: "spring", stiffness: 260, damping: 24 } : { duration: 0 }}
      >
        <div className="face face-front">
          <span className="stage-pill">{card.stage_name}</span>
          <div className="face-word">
            <ArticleTag article={card.article} />
            <h2 lang="de">{card.german}</h2>
          </div>
          <span className="muted small">{card.reason === "due" ? "fällig" : "zum Üben"} · tippen zum Umdrehen</span>
        </div>
        <div className="face face-back" aria-hidden={!flipped}>
          <h3 lang="de">{card.headword}</h3>
          <p className="intro-meaning">{card.meaning}</p>
          {card.plural && <p className="muted small">Plural: {card.plural}</p>}
          <blockquote className="example">
            <p lang="de">{card.example}</p>
            <footer>{card.translation}</footer>
          </blockquote>
        </div>
      </motion.div>
      <motion.div className="tint tint-again" style={{ opacity: tintLeft }} />
      <motion.div className="tint tint-good" style={{ opacity: tintRight }} />
      <motion.div className="tint tint-easy" style={{ opacity: tintUp }} />
      {hint && <div className={`swipe-label label-${hint}`}>{RATING_LABEL[hint]}</div>}
    </motion.div>
  );
}

interface DeckProps {
  cards: Card[];
  onRate: (card: Card, rating: FsrsRating) => Promise<string>;
  onUndo: (token: string) => Promise<boolean>;
  onFlip?: (card: Card, toBack: boolean) => void;
  onEmpty?: () => void;
}

interface Rated {
  card: Card;
  rating: FsrsRating;
  token: Promise<string>;
  at: number;
}

export function FlashcardDeck({ cards, onRate, onUndo, onFlip }: DeckProps) {
  const animate = useAnimations();
  const [index, setIndex] = useState(0);
  const [last, setLast] = useState<Rated | null>(null);
  const [direction, setDirection] = useState<FsrsRating>("good");
  const [returning, setReturning] = useState<FsrsRating | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!last) return;
    const timer = setTimeout(() => setLast(null), UNDO_MS);
    return () => clearTimeout(timer);
  }, [last]);

  const rate = (rating: FsrsRating) => {
    const card = cards[index];
    if (!card) return;
    setDirection(rating);
    setReturning(null);
    const token = onRate(card, rating);
    token.catch(() => setMessage("Bewertung konnte nicht gespeichert werden."));
    setLast({ card, rating, token, at: Date.now() });
    setIndex((i) => i + 1);
  };

  const undo = async () => {
    if (!last) return;
    const rated = last;
    setLast(null);
    try {
      const ok = await onUndo(await rated.token);
      if (!ok) {
        setMessage("Zu spät zum Rückgängigmachen.");
        return;
      }
      haptic("light");
      setReturning(rated.rating);
      setIndex((i) => Math.max(0, i - 1));
    } catch {
      setMessage("Rückgängig ging nicht.");
    }
  };

  const visible = cards.slice(index, index + 3);
  const exitTo = (rating: FsrsRating) => ({
    ...flingTarget(rating),
    opacity: 0,
    transition: { duration: animate ? 0.3 : 0 },
  });

  return (
    <div className="deck-wrap">
      <div className="deck" aria-live="polite">
        {visible.length === 0 && (
          <div className="deck-empty">
            <p className="big-emoji" aria-hidden>✓</p>
            <p>Alles wiederholt!</p>
          </div>
        )}
        <AnimatePresence custom={direction} initial={false}>
          {visible
            .map((card, depth) => (
              <motion.div
                key={card.id}
                className="deck-slot"
                custom={direction}
                style={{ zIndex: 10 - depth }}
                initial={depth === 0 && returning && animate ? { ...flingTarget(returning), opacity: 0 } : false}
                animate={{ scale: 1 - depth * 0.05, y: depth * 14, x: 0, opacity: depth > 1 ? 0.6 : 1 }}
                exit={exitTo(direction)}
                transition={animate ? { type: "spring", stiffness: 300, damping: 28 } : { duration: 0 }}
              >
                {depth === 0 ? (
                  <SwipeCard card={card} onRate={rate} onFlip={(toBack) => onFlip?.(card, toBack)} />
                ) : (
                  <div className="flashcard flashcard-behind" aria-hidden>
                    <div className="face face-front" />
                  </div>
                )}
              </motion.div>
            ))
            .reverse()}
        </AnimatePresence>
      </div>
      <div className="rating-buttons" role="group" aria-label="Bewerten">
        {RATINGS.map((rating) => (
          <button key={rating} type="button" className={`rate rate-${rating}`}
            disabled={!cards[index]} onClick={() => {
              haptic("medium");
              rate(rating);
            }}>
            {RATING_LABEL[rating]}
          </button>
        ))}
      </div>
      <p className="swipe-help muted small">← Nochmal · Gut → · ↑ Leicht</p>
      <AnimatePresence>
        {last && (
          <motion.div className="toast" role="status"
            initial={animate ? { y: 60, opacity: 0 } : false} animate={{ y: 0, opacity: 1 }}
            exit={animate ? { y: 60, opacity: 0 } : { opacity: 0 }}>
            <span>{last.card.german}: {RATING_LABEL[last.rating]}</span>
            <button type="button" className="link-btn" onClick={undo}>Rückgängig</button>
          </motion.div>
        )}
      </AnimatePresence>
      {message && (
        <div className="toast toast-error" role="alert" onClick={() => setMessage(null)}>{message}</div>
      )}
    </div>
  );
}

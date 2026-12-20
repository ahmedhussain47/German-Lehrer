import { motion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import type { Bootstrap, Lesson, Unit } from "../lib/api";
import { haptic } from "../lib/telegram";
import { ErrorBox, ProgressBar, Spinner, useAnimations, useApi } from "../lib/ui";

const OFFSETS = [0, 46, 70, 46, 0, -46, -70, -46];

function LessonNode({ unit, lesson, position, unlocked, onStart }: {
  unit: Unit;
  lesson: Lesson;
  position: number;
  unlocked: boolean;
  onStart: () => void;
}) {
  const animate = useAnimations();
  const locked = lesson.state === "locked";
  const label = `${unit.title}, Lektion ${lesson.index + 1}: ${lesson.title}. ${
    lesson.state === "completed" ? "Abgeschlossen" : locked ? "Gesperrt" : "Jetzt lernen"}`;
  return (
    <motion.div className="node-row" style={{ x: OFFSETS[position % OFFSETS.length] }}>
      <motion.button
        type="button"
        className={`node node-${lesson.state} ${unlocked && animate ? "node-unlocked" : ""}`}
        disabled={locked}
        aria-label={label}
        onClick={() => {
          haptic("light");
          onStart();
        }}
        initial={unlocked && animate ? { scale: 0.4, rotate: -20 } : false}
        animate={{ scale: 1, rotate: 0 }}
        transition={{ type: "spring", stiffness: 260, damping: 14, delay: 0.25 }}
        whileTap={animate && !locked ? { scale: 0.92 } : undefined}
      >
        <span className="node-face" aria-hidden>
          {lesson.state === "completed" ? "✓" : locked ? "🔒" : unit.icon}
        </span>
        {lesson.state !== "locked" && (
          <svg className="node-ring" viewBox="0 0 64 64" aria-hidden>
            <circle cx="32" cy="32" r="29" pathLength={1} strokeDasharray={`${lesson.strength} 1`} />
          </svg>
        )}
      </motion.button>
      <span className="node-title">{lesson.title}</span>
    </motion.div>
  );
}

export function PathScreen({ boot, onStart, onReview }: {
  boot: Bootstrap;
  onStart: (unit: string, lesson: number) => void;
  onReview: () => void;
}) {
  const api = useApi();
  const [units, setUnits] = useState<Unit[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const previous = useRef<Map<string, string>>(new Map());
  const [unlocked, setUnlocked] = useState<Set<string>>(new Set());
  const currentRef = useRef<HTMLDivElement>(null);

  const load = () => {
    setError(null);
    api.path().then((data) => {
      const fresh = new Set<string>();
      for (const unit of data.units) {
        for (const lesson of unit.lessons) {
          const key = `${unit.key}:${lesson.index}`;
          if (previous.current.get(key) === "locked" && lesson.state === "current") fresh.add(key);
          previous.current.set(key, lesson.state);
        }
      }
      setUnlocked(fresh);
      setUnits(data.units);
    }).catch((e) => setError(e.message));
  };
  useEffect(load, [api]);
  useEffect(() => {
    currentRef.current?.scrollIntoView?.({ block: "center" });
  }, [units === null]);

  return (
    <div className="path-screen">
      <header className="top-stats">
        <span className="stat-chip streak" aria-label={`${boot.streak.current} Tage in Folge`}>
          🔥 {boot.streak.current}
          {boot.streak.freeze_available && <span className="freeze" title="Streak-Schutz verfügbar">❄</span>}
        </span>
        <div className="goal">
          <span className="small">{boot.xp.today}/{boot.xp.goal} XP heute</span>
          <ProgressBar value={boot.xp.today / Math.max(1, boot.xp.goal)} label="Tagesziel" />
        </div>
        {boot.due > 0 && (
          <button type="button" className="stat-chip due" onClick={onReview}>
            🗂 {boot.due}
          </button>
        )}
      </header>
      {error && <ErrorBox message={error} onRetry={load} />}
      {!units && !error && <div className="center"><Spinner /></div>}
      {units?.map((unit) => (
        <section key={unit.key} className={`unit unit-${unit.kind}`} ref={unit.current ? currentRef : undefined}>
          <div className="unit-head">
            <span className="unit-icon" aria-hidden>{unit.icon}</span>
            <div>
              <h2>{unit.title}</h2>
              <p className="muted small">{unit.subtitle}</p>
            </div>
            <span className="unit-count">{unit.completed}/{unit.lessons.length}</span>
          </div>
          {unit.lessons.length === 0 ? (
            <p className="muted small unit-empty">Neue Wörter für dieses Thema kommen bald.</p>
          ) : (
            <div className="nodes">
              {unit.lessons.map((lesson, i) => (
                <LessonNode key={lesson.index} unit={unit} lesson={lesson} position={i}
                  unlocked={unlocked.has(`${unit.key}:${lesson.index}`)}
                  onStart={() => onStart(unit.key, lesson.index)} />
              ))}
            </div>
          )}
        </section>
      ))}
    </div>
  );
}

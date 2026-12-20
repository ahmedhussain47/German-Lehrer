import { animate as animateValue, motion } from "motion/react";
import { useEffect, useState } from "react";
import type { Summary } from "../lib/api";
import { haptic } from "../lib/telegram";
import { ActionBar, ProgressBar, useAnimations } from "../lib/ui";

const BURST = Array.from({ length: 14 }, (_, i) => i);

export function useCountUp(target: number, enabled: boolean, duration = 0.9): number {
  const [value, setValue] = useState(enabled ? 0 : target);
  useEffect(() => {
    if (!enabled) {
      setValue(target);
      return;
    }
    const controls = animateValue(0, target, {
      duration,
      ease: "easeOut",
      onUpdate: (v) => setValue(Math.round(v)),
    });
    return () => controls.stop();
  }, [target, enabled, duration]);
  return value;
}

function Burst() {
  return (
    <div className="burst" aria-hidden>
      {BURST.map((i) => {
        const angle = (i / BURST.length) * Math.PI * 2;
        const distance = 90 + (i % 3) * 26;
        return (
          <motion.span
            key={i}
            className={`burst-dot burst-${i % 4}`}
            initial={{ x: 0, y: 0, opacity: 1, scale: 0.6 }}
            animate={{ x: Math.cos(angle) * distance, y: Math.sin(angle) * distance, opacity: 0, scale: 1 }}
            transition={{ duration: 0.9, ease: "easeOut", delay: 0.15 }}
          />
        );
      })}
    </div>
  );
}

export function SummaryScreen({ summary, onDone }: { summary: Summary; onDone: () => void }) {
  const animate = useAnimations();
  const xp = useCountUp(summary.xp, animate);
  const celebrate = summary.status === "completed" && (summary.perfect || summary.streak.new_record);
  useEffect(() => {
    haptic(summary.status === "completed" ? "success" : "warning");
  }, [summary.status]);

  return (
    <div className="summary">
      <div className="summary-hero">
        {celebrate && animate && <Burst />}
        <h1>{summary.status === "completed" ? (summary.perfect ? "Perfekte Lektion!" : "Lektion geschafft!") : "Keine Herzen mehr"}</h1>
        <motion.div className="xp-big" aria-label={`${summary.xp} XP`}
          initial={animate ? { scale: 0.6, opacity: 0 } : false} animate={{ scale: 1, opacity: 1 }}>
          +{xp} <small>XP</small>
        </motion.div>
      </div>

      <div className="stat-row">
        <div className="stat">
          <span className="stat-value">{Math.round(summary.accuracy * 100)}%</span>
          <span className="stat-label">Genauigkeit</span>
        </div>
        <div className="stat">
          <motion.span className="stat-value streak-value" key={summary.streak.current}
            initial={animate && summary.streak.increased ? { scale: 1.6 } : false} animate={{ scale: 1 }}
            transition={{ type: "spring", stiffness: 300, damping: 12, delay: 0.4 }}>
            🔥 {summary.streak.current}
          </motion.span>
          <span className="stat-label">{summary.streak.new_record ? "Neuer Rekord!" : "Tage in Folge"}</span>
        </div>
        <div className="stat">
          <span className="stat-value">{summary.answered}</span>
          <span className="stat-label">Aufgaben</span>
        </div>
      </div>

      <section className="card">
        <h3>Tagesziel {summary.daily_xp}/{summary.daily_goal} XP</h3>
        <ProgressBar value={summary.daily_xp / Math.max(1, summary.daily_goal)} label="Tagesziel" />
      </section>

      {summary.words.length > 0 && (
        <section className="card">
          <h3>Geübte Wörter</h3>
          <ul className="word-list compact">
            {summary.words.map((w) => (
              <li key={w.id}>
                <span lang="de">{w.headword}</span>
                <span className="muted">{w.meaning}</span>
                <span className="stage-pill">{w.stage_name}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {summary.mistakes.length > 0 && (
        <section className="card">
          <h3>Nochmal anschauen</h3>
          <ul className="word-list compact">
            {summary.mistakes.map((m, i) => (
              <li key={i}>
                <span lang="de">{m.expected}</span>
                {m.headword && m.headword !== m.expected && <span className="muted">{m.headword}</span>}
              </li>
            ))}
          </ul>
          <p className="hint subtle">Diese Wörter kommen bald in deinen Wiederholungen.</p>
        </section>
      )}
      <ActionBar text="Weiter" visible enabled onClick={onDone} />
    </div>
  );
}

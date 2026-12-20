import { motion } from "motion/react";
import { useEffect, useState } from "react";
import type { Profile } from "../lib/api";
import { ErrorBox, ProgressBar, Spinner, useAnimations, useApi } from "../lib/ui";

const DAY = ["So", "Mo", "Di", "Mi", "Do", "Fr", "Sa"];

function WeekChart({ week, goal }: { week: Profile["week"]; goal: number }) {
  const animate = useAnimations();
  const max = Math.max(goal, ...week.map((d) => d.xp), 1);
  return (
    <div className="week" role="img" aria-label={`XP der letzten 7 Tage: ${week.map((d) => d.xp).join(", ")}`}>
      {week.map((d, i) => (
        <div key={d.date} className="week-col">
          <span className="week-xp small">{d.xp || ""}</span>
          <div className="week-track">
            <motion.div className={`week-bar ${d.xp >= goal ? "is-goal" : ""}`}
              initial={animate ? { scaleY: 0 } : false} animate={{ scaleY: d.xp / max }}
              transition={animate ? { delay: i * 0.04, type: "spring", stiffness: 160, damping: 20 } : { duration: 0 }} />
          </div>
          <span className="small muted">{DAY[new Date(`${d.date}T12:00:00`).getDay()]}</span>
        </div>
      ))}
    </div>
  );
}

export function ProfileScreen({ name, onSettings }: { name: string; onSettings: () => void }) {
  const api = useApi();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = () => {
    setError(null);
    api.profile().then(setProfile).catch((e) => setError(e.message));
  };
  useEffect(load, [api]);

  if (error) return <ErrorBox message={error} onRetry={load} />;
  if (!profile) return <div className="center"><Spinner /></div>;
  const p = profile;
  return (
    <div className="profile-screen">
      <header className="screen-head row">
        <h1>{name ? `Hallo, ${name}` : "Profil"}</h1>
        <button type="button" className="icon-btn" onClick={onSettings} aria-label="Einstellungen">⚙</button>
      </header>
      <div className="stat-row">
        <div className="stat">
          <span className="stat-value">🔥 {p.streak.current}</span>
          <span className="stat-label">Serie · Rekord {p.streak.best}</span>
        </div>
        <div className="stat">
          <span className="stat-value">{p.xp.total}</span>
          <span className="stat-label">XP gesamt</span>
        </div>
        <div className="stat">
          <span className="stat-value">{p.words.learned}</span>
          <span className="stat-label">Wörter gelernt</span>
        </div>
      </div>
      <p className="muted small freeze-line">
        {p.streak.freeze_available ? "❄ Streak-Schutz diese Woche verfügbar" : "❄ Streak-Schutz diese Woche schon genutzt"}
      </p>
      <section className="card">
        <h3>Diese Woche</h3>
        <WeekChart week={p.week} goal={p.xp.goal} />
        <p className="small muted">Heute {p.xp.today}/{p.xp.goal} XP</p>
      </section>
      <section className="card grid-2">
        <div><b>{p.words.mastered}</b><span className="muted small">gefestigt</span></div>
        <div><b>{p.words.due}</b><span className="muted small">fällig</span></div>
        <div><b>{Math.round(p.accuracy * 100)}%</b><span className="muted small">Genauigkeit</span></div>
        <div><b>{Math.round(p.reviews.accuracy * 100)}%</b><span className="muted small">Wiederholungen ({p.reviews.count})</span></div>
      </section>
      {p.topics.length > 0 && (
        <section className="card">
          <h3>Stärken nach Thema</h3>
          <ul className="topic-list">
            {p.topics.map((t) => (
              <li key={t.topic}>
                <span className="small">{t.topic}</span>
                <ProgressBar value={t.accuracy} label={`${t.topic}: ${Math.round(t.accuracy * 100)}%`} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {p.mistakes.length > 0 && (
        <section className="card">
          <h3>Häufige Fehler</h3>
          <ul className="word-list compact">
            {p.mistakes.map((m, i) => (
              <li key={i}><span>{m.description}</span><span className="muted small">{m.category} · {m.count}×</span></li>
            ))}
          </ul>
        </section>
      )}
      <p className="muted small center-text">KI-Anfragen heute noch verfügbar: {p.ai_remaining}</p>
    </div>
  );
}

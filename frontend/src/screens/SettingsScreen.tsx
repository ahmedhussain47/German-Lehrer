import { useState } from "react";
import type { Settings } from "../lib/api";
import { haptic } from "../lib/telegram";
import { ErrorBox, useApi } from "../lib/ui";

function Toggle({ label, hint, checked, onChange }: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="setting">
      <span>
        {label}
        {hint && <small className="muted">{hint}</small>}
      </span>
      <input type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} />
    </label>
  );
}

function Choice<T extends string | number>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <label className="setting">
      <span>{label}</span>
      <select value={String(value)} onChange={(e) => {
        const raw = e.target.value;
        onChange((typeof value === "number" ? Number(raw) : raw) as T);
      }}>
        {options.map(([v, text]) => <option key={String(v)} value={String(v)}>{text}</option>)}
      </select>
    </label>
  );
}

export function SettingsScreen({ settings, onChange }: { settings: Settings; onChange: (s: Settings) => void }) {
  const api = useApi();
  const [error, setError] = useState<string | null>(null);
  const update = (patch: Partial<Settings>) => {
    setError(null);
    haptic("light");
    onChange({ ...settings, ...patch }); // optimistic
    api.updateSettings(patch).then(onChange).catch((e) => {
      setError(e.message);
      onChange(settings);
    });
  };
  const s = settings;
  return (
    <div className="settings-screen">
      <header className="screen-head"><h1>Einstellungen</h1>
        <p className="muted small">Gilt auch im Bot – beide nutzen dieselben Einstellungen.</p></header>
      {error && <ErrorBox message={error} />}
      <section className="card">
        <h3>Lernen</h3>
        <Choice label="Tagesziel" value={s.daily_xp_goal} onChange={(v) => update({ daily_xp_goal: v })}
          options={[[10, "10 XP · locker"], [30, "30 XP · normal"], [50, "50 XP · ernsthaft"], [80, "80 XP · intensiv"]]} />
        <Choice label="Niveau" value={s.level} onChange={(v) => update({ level: v })}
          options={[["B1", "B1"], ["B2", "B2"], ["C1", "C1"]]} />
        <Choice label="Erklärungen" value={s.explanation_language} onChange={(v) => update({ explanation_language: v })}
          options={[["en", "Englisch"], ["de", "Deutsch"]]} />
        <Toggle label="Herzen" hint="5 Fehler pro Lektion erlaubt" checked={s.hearts_enabled}
          onChange={(v) => update({ hearts_enabled: v })} />
      </section>
      <section className="card">
        <h3>App</h3>
        <Toggle label="Animationen" hint="Aus: alles sofort, ohne Bewegung" checked={s.animations}
          onChange={(v) => update({ animations: v })} />
        <Toggle label="Aussprache beim Umdrehen" checked={s.audio_on_flip}
          onChange={(v) => update({ audio_on_flip: v })} />
      </section>
      <section className="card">
        <h3>Bot-Benachrichtigungen</h3>
        <Choice label="Neue Wörter pro Tag" value={s.daily_target} onChange={(v) => update({ daily_target: v })}
          options={[[5, "5"], [10, "10"], [15, "15"], [20, "20"], [30, "30"]]} />
        <Toggle label="Pausiert" checked={s.paused} onChange={(v) => update({ paused: v })} />
        <Toggle label="Erinnerung an Wiederholungen" checked={s.review_reminders}
          onChange={(v) => update({ review_reminders: v })} />
        <p className="muted small">{s.start_time}–{s.end_time} · alle {s.interval_minutes} Min · {s.timezone}</p>
      </section>
    </div>
  );
}

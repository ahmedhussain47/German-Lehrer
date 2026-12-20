import { AnimatePresence, MotionConfig, motion } from "motion/react";
import { useCallback, useEffect, useState } from "react";
import { ApiError, canAuthenticate, type Bootstrap, type Settings, type Summary } from "./lib/api";
import { haptic } from "./lib/telegram";
import { ApiContext, ErrorBox, PrefsContext, Spinner, useApi, useBackButton } from "./lib/ui";
import { api as realApi, type Api } from "./lib/api";
import { LessonScreen } from "./screens/LessonScreen";
import { PathScreen } from "./screens/PathScreen";
import { ProfileScreen } from "./screens/ProfileScreen";
import { ReviewScreen } from "./screens/ReviewScreen";
import { SettingsScreen } from "./screens/SettingsScreen";
import { SummaryScreen } from "./screens/SummaryScreen";
import { WordsScreen } from "./screens/WordsScreen";

type Tab = "path" | "review" | "words" | "profile";
type Overlay =
  | { name: "lesson"; unit: string; lesson: number }
  | { name: "summary"; summary: Summary }
  | { name: "settings" }
  | null;

const TABS: { tab: Tab; label: string; icon: string }[] = [
  { tab: "path", label: "Lernen", icon: "🧭" },
  { tab: "review", label: "Karten", icon: "🗂" },
  { tab: "words", label: "Wörter", icon: "📖" },
  { tab: "profile", label: "Profil", icon: "📈" },
];

function reducedMotionPreferred(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function Shell() {
  const api = useApi();
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [error, setError] = useState<{ message: string; auth: boolean } | null>(null);
  const [tab, setTab] = useState<Tab>("path");
  const [overlay, setOverlay] = useState<Overlay>(null);
  const [pathKey, setPathKey] = useState(0);

  const refresh = useCallback(() => {
    api.bootstrap().then((b) => {
      setBoot(b);
      setError(null);
    }).catch((e) => setError({ message: e.message, auth: e instanceof ApiError && e.status === 401 }));
  }, [api]);
  useEffect(refresh, [refresh]);

  const closeOverlay = useCallback(() => {
    setOverlay(null);
    setPathKey((k) => k + 1);
    refresh();
  }, [refresh]);
  useBackButton(overlay && overlay.name !== "lesson" ? closeOverlay : null);

  const animations = (boot?.settings.animations ?? true) && !reducedMotionPreferred();

  if (error && !boot) {
    return (
      <div className="center gate">
        <h1>Lernwerk</h1>
        {error.auth || !canAuthenticate()
          ? <p>Bitte öffne die App über den Bot in Telegram (/app).</p>
          : <ErrorBox message={error.message} onRetry={refresh} />}
      </div>
    );
  }
  if (!boot) return <div className="center"><Spinner /></div>;

  const updateSettings = (settings: Settings) => setBoot({ ...boot, settings, xp: { ...boot.xp, goal: settings.daily_xp_goal } });
  const slide = animations
    ? { initial: { x: "100%" }, animate: { x: 0 }, exit: { x: "100%" }, transition: { type: "spring" as const, stiffness: 380, damping: 38 } }
    : { initial: false as const, animate: { x: 0 }, exit: { opacity: 0 }, transition: { duration: 0 } };

  return (
    <PrefsContext.Provider value={{ animations, audioOnFlip: boot.settings.audio_on_flip }}>
      <MotionConfig reducedMotion={animations ? "never" : "always"}>
        <div className={`app ${animations ? "" : "no-anim"}`}>
          <AnimatePresence mode="wait" initial={false}>
            <motion.div key={tab} className="tab-view"
              initial={animations ? { opacity: 0, y: 8 } : false}
              animate={{ opacity: 1, y: 0 }} exit={animations ? { opacity: 0 } : undefined}
              transition={{ duration: animations ? 0.16 : 0 }}>
              {tab === "path" && (
                <PathScreen key={pathKey} boot={boot} onReview={() => setTab("review")}
                  onStart={(unit, lesson) => setOverlay({ name: "lesson", unit, lesson })} />
              )}
              {tab === "review" && <ReviewScreen onChanged={refresh} />}
              {tab === "words" && <WordsScreen />}
              {tab === "profile" && (
                <ProfileScreen name={boot.user.first_name} onSettings={() => setOverlay({ name: "settings" })} />
              )}
            </motion.div>
          </AnimatePresence>
          <nav className="tabbar" aria-label="Navigation">
            {TABS.map((t) => (
              <button key={t.tab} type="button" className={tab === t.tab ? "is-active" : ""}
                aria-current={tab === t.tab ? "page" : undefined}
                onClick={() => {
                  haptic("select");
                  setTab(t.tab);
                }}>
                <span aria-hidden>{t.icon}</span>
                <span>{t.label}</span>
                {t.tab === "review" && boot.due > 0 && <span className="dot">{boot.due}</span>}
              </button>
            ))}
          </nav>
          <AnimatePresence>
            {overlay && (
              <motion.div key={overlay.name} className="overlay" {...slide}>
                {overlay.name === "lesson" && (
                  <LessonScreen unit={overlay.unit} lesson={overlay.lesson} onExit={closeOverlay}
                    onFinish={(summary) => setOverlay({ name: "summary", summary })} />
                )}
                {overlay.name === "summary" && <SummaryScreen summary={overlay.summary} onDone={closeOverlay} />}
                {overlay.name === "settings" && <SettingsScreen settings={boot.settings} onChange={updateSettings} />}
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      </MotionConfig>
    </PrefsContext.Provider>
  );
}

export function App({ api = realApi }: { api?: Api }) {
  return (
    <ApiContext.Provider value={api}>
      <Shell />
    </ApiContext.Provider>
  );
}

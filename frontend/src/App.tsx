import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import {
  ApiError,
  AuthenticationRequiredError,
  LocalAuthenticationRequiredError,
  learningApi,
} from "./api";
import type { LearningApi } from "./api";
import { ActivityPanel } from "./components/ActivityPanel";
import { ChatPanel } from "./components/ChatPanel";
import { initializeTelegram, haptic } from "./telegram";
import type {
  ActivityResponse,
  Category,
  ChatMessage,
  LearningProgress,
  LearnerProfile,
  LearningMode,
  ReviewRating,
} from "./types";

import { FlashcardsScreen } from "./components/FlashcardsScreen";

type Screen = "home" | "learn" | "review" | "tutor" | "profile" | "flashcards" | "vocabulary" | "connectors";
type Theme = "light" | "dark";

const categories: Array<{ value: Category; label: string; glyph: string }> = [
  { value: "vocabulary", label: "Vocabulary", glyph: "W" },
  { value: "grammar", label: "Grammar", glyph: "§" },
  { value: "expressions_collocations", label: "Expressions", glyph: "“" },
  { value: "verbs_with_prepositions", label: "Prepositions", glyph: "↗" },
  { value: "connectors", label: "Connectors", glyph: "∿" },
  { value: "b2_exam_topics", label: "B2 topics", glyph: "B2" },
];

const navigation: Array<{ page: Screen; label: string; icon: string }> = [
  { page: "home", label: "Home", icon: "M3 10.8 12 3l9 7.8v9.7a.5.5 0 0 1-.5.5h-6v-6h-5v6h-6a.5.5 0 0 1-.5-.5z" },
  { page: "learn", label: "Learn", icon: "M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21zm0 0v15.5M8 7h8M8 11h7" },
  { page: "review", label: "Review", icon: "M20 7v5h-5M4 17v-5h5m-4.1-3A8 8 0 0 1 19 7l1 5M5 12l-1 5a8 8 0 0 0 14.1 2" },
  { page: "tutor", label: "AI Tutor", icon: "M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v9a2.5 2.5 0 0 1-2.5 2.5H10l-5 4v-4.3A2.5 2.5 0 0 1 4 14.5zM8 8h8M8 12h5" },
  { page: "vocabulary", label: "Vocabulary", icon: "📚" },
  { page: "flashcards", label: "Smart Flashcards", icon: "🃏" },
  { page: "connectors", label: "Logical Connectors", icon: "➡" },
  { page: "profile", label: "Profile", icon: "M20 21a8 8 0 0 0-16 0m8-10a4 4 0 1 0 0-8 4 4 0 0 0 0 8" },
];

interface AppProps {
  api?: LearningApi;
}

export function App({ api = learningApi }: AppProps) {
  const [screen, setScreen] = useState<Screen>("home");
  const [theme, setTheme] = useState<Theme>(() => {
    if (typeof window === "undefined") return "light";
    try {
      const storage = window.localStorage;
      return storage?.getItem("lernwerk-theme") === "dark" ? "dark" : "light";
    } catch (error) {
      if (error instanceof DOMException) return "light";
      throw error;
    }
  });
  const [profile, setProfile] = useState<LearnerProfile | null>(null);
  const [progress, setProgress] = useState<LearningProgress | null>(null);
  const [activity, setActivity] = useState<ActivityResponse | null>(null);
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [booting, setBooting] = useState(true);
  const [authError, setAuthError] = useState("");
  const [authCanRetry, setAuthCanRetry] = useState(false);
  const [localAuthSetupRequired, setLocalAuthSetupRequired] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [taskError, setTaskError] = useState("");
  const [notice, setNotice] = useState("");
  const [retryAction, setRetryAction] = useState<(() => Promise<void>) | null>(null);
  const [lessonMode, setLessonMode] = useState<LearningMode>("graded_recall");
  const [selectedCategory, setSelectedCategory] = useState<Category | null>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage?.setItem("lernwerk-theme", theme);
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
    }
  }, [theme]);

  const loadWorkspace = useCallback(async () => {
    const [nextProfile, nextProgress, currentActivity, history] = await Promise.all([
      api.getProfile(),
      api.getProgress(),
      api.getActivity(),
      api.getChatHistory(),
    ]);
    setProfile(nextProfile);
    setProgress(nextProgress);
    setActivity(currentActivity.activity_id ? currentActivity : null);
    setChatMessages(history);
  }, [api]);

  useEffect(() => {
    let active = true;
    initializeTelegram();
    void (async () => {
      try {
        await api.initialize();
        await loadWorkspace();
      } catch (error) {
        if (active) {
          setAuthError(errorMessage(error));
          setAuthCanRetry(!(error instanceof AuthenticationRequiredError));
          setLocalAuthSetupRequired(
            error instanceof LocalAuthenticationRequiredError
              ? error.setupRequired
              : null,
          );
        }
      } finally {
        if (active) setBooting(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [api, loadWorkspace]);

  const runTask = useCallback(
    async (operation: () => Promise<void>, canRetry = true): Promise<void> => {
      setBusy(true);
      setTaskError("");
      setNotice("");
      setRetryAction(canRetry ? () => operation : null);
      try {
        await operation();
      } catch (error) {
        if (error instanceof AuthenticationRequiredError) {
          setAuthError(error.message);
          setAuthCanRetry(false);
          setLocalAuthSetupRequired(
            error instanceof LocalAuthenticationRequiredError
              ? error.setupRequired
              : null,
          );
        } else {
          setTaskError(errorMessage(error));
        }
      } finally {
        setBusy(false);
      }
    },
    [],
  );

  const refreshWorkspace = useCallback(
    () => runTask(loadWorkspace, true),
    [loadWorkspace, runTask],
  );

  const retryBootstrap = useCallback(() => {
    setBooting(true);
    setAuthError("");
    setAuthCanRetry(false);
    void (async () => {
      try {
        await api.initialize();
        await loadWorkspace();
      } catch (error) {
        setAuthError(errorMessage(error));
        setAuthCanRetry(!(error instanceof AuthenticationRequiredError));
        setLocalAuthSetupRequired(
          error instanceof LocalAuthenticationRequiredError
            ? error.setupRequired
            : null,
        );
      } finally {
        setBooting(false);
      }
    })();
  }, [api, loadWorkspace]);

  const authenticateLocally = useCallback(
    async (password: string) => {
      setBooting(true);
      setAuthError("");
      try {
        if (localAuthSetupRequired) {
          await api.setupLocalPassword(password);
        } else {
          await api.loginLocal(password);
        }
        setLocalAuthSetupRequired(null);
        await loadWorkspace();
      } catch (error) {
        setAuthError(errorMessage(error));
        setLocalAuthSetupRequired(
          error instanceof LocalAuthenticationRequiredError
            ? error.setupRequired
            : localAuthSetupRequired,
        );
      } finally {
        setBooting(false);
      }
    },
    [api, loadWorkspace, localAuthSetupRequired],
  );

  const signOutLocally = useCallback(async () => {
    setBooting(true);
    try {
      await api.logout();
      setLocalAuthSetupRequired(false);
      setAuthError("You have signed out. Sign in again to continue.");
    } catch (error) {
      setTaskError(errorMessage(error));
    } finally {
      setBooting(false);
    }
  }, [api]);

  // Handle password change from profile screen
  const handleChangePassword = useCallback(() => {
    const current = prompt("Enter your current password:");
    if (!current) return;
    const newPass = prompt("Enter new password (min 14 chars):");
    if (!newPass || newPass.length < 14) {
      alert("New password must be at least 14 characters.");
      return;
    }
    api.resetLocalPassword(current, newPass).then(
        () => {
        setAuthError("Password changed. You'll be signed out.");
        setLocalAuthSetupRequired(true);
        api.logout();
      },
        (error: unknown) => {
          setAuthError(error instanceof Error ? error.message : "Failed to change password.");
      }
    );
  }, [api]);

  const startActivity = useCallback(
    (category: Category | null, mode: LearningMode) => {
      void runTask(async () => {
        const result = await api.startActivity(category, mode);
        setActivity(result.activity_id ? result : null);
        setNotice(result.activity_id ? "" : result.message);
        setScreen("learn");
      });
    },
    [api, runTask],
  );

  const startReview = useCallback(() => {
    setScreen("review");
    void runTask(async () => {
      const result = await api.startReview();
      setActivity(result.activity_id ? result : null);
      setNotice(result.activity_id ? "" : result.message);
    });
  }, [api, runTask]);

  const revealActivity = useCallback(() => {
    if (!activity?.activity_id || activity.revision === null) return;
    void runTask(async () => {
      setActivity(await api.reveal(activity.activity_id!, activity.revision!));
    });
  }, [activity, api, runTask]);

  const submitAnswer = useCallback(
    (answer: string) => {
      if (!activity?.activity_id || activity.revision === null) return;
      void runTask(async () => {
        const evaluation = await api.answer(
          activity.activity_id!,
          activity.revision!,
          answer,
        );
        setActivity((current) =>
          current
            ? {
                ...current,
                revision: evaluation.revision,
                state: evaluation.state,
                evaluation,
              }
            : current,
        );
        haptic(evaluation.score >= 0.8 ? "success" : "error");
        const refreshedProgress = await api.getProgress();
        setProgress(refreshedProgress);
      });
    },
    [activity, api, runTask],
  );

  const rateActivity = useCallback(
    (rating: ReviewRating) => {
      if (!activity?.activity_id || activity.revision === null) return;
      void runTask(async () => {
        setActivity(
          await api.rate(activity.activity_id!, activity.revision!, rating),
        );
        haptic("medium");
        const [refreshedProfile, refreshedProgress] = await Promise.all([
          api.getProfile(),
          api.getProgress(),
        ]);
        setProfile(refreshedProfile);
        setProgress(refreshedProgress);
      });
    },
    [activity, api, runTask],
  );

  const nextActivity = useCallback(() => {
    if (screen === "review") {
      startReview();
    } else {
      startActivity(null, activity?.mode ?? lessonMode);
    }
  }, [activity?.mode, lessonMode, screen, startActivity, startReview]);

  const sendChat = useCallback(
    (message: string) => {
      setChatMessages((current) => [...current, { role: "user", content: message }]);
      return runTask(
        async () => {
          const response = await api.sendMessage(message);
          setChatMessages((current) => [
            ...current,
            { role: "assistant", content: response.message },
          ]);
        },
        false,
      );
    },
    [api, runTask],
  );

  const saveDailyGoal = useCallback(
    (goal: number | null) =>
      runTask(async () => {
        await api.setDailyGoal(goal);
        setProfile(await api.getProfile());
      }),
    [api, runTask],
  );

  const navigate = (page: Screen) => {
    haptic("light");
    setScreen(page);
    setNotice("");
    setTaskError("");
    if (page === "review") startReview();
  };

  const headerTitle = useMemo(
    () => navigation.find((item) => item.page === screen)?.label ?? "Home",
    [screen],
  );

  if (booting) {
    return <LoadingScreen />;
  }
  if (authError) {
    return (
      <AuthenticationScreen
        message={authError}
        onRetry={authCanRetry ? retryBootstrap : undefined}
        localAuthSetupRequired={localAuthSetupRequired}
        onLocalAuth={localAuthSetupRequired === null ? undefined : authenticateLocally}
        busy={booting}
      />
    );
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <button className="brand-lockup" onClick={() => navigate("home")} aria-label="Lernwerk home">
          <span className="brand-mark">L</span>
          <span>
            <strong>LERNWERK</strong>
            <small>DEUTSCH · B2 STUDIO</small>
          </span>
        </button>
        <div className="topbar-actions">
          <span className="header-caption">{headerTitle}</span>
          <button
            className="theme-toggle"
            onClick={() => setTheme((current) => (current === "light" ? "dark" : "light"))}
            aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
          >
            {theme === "light" ? "☾" : "☀"}
          </button>
        </div>
      </header>

      {taskError && (
        <div className="error-banner" role="alert">
          <span>{taskError}</span>
          {retryAction && (
            <button
              className="text-button"
              onClick={() => void runTask(retryAction, false)}
              disabled={busy}
            >
              Try again
            </button>
          )}
        </div>
      )}
      {notice && <div className="notice-banner" role="status">{notice}</div>}

      <AnimatePresence mode="wait">
        <motion.main
          className="page-content"
          key={screen}
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -6 }}
          transition={{ duration: 0.18 }}
        >
          {screen === "home" && profile && progress && (
            <HomeScreen
              profile={profile}
              progress={progress}
              activity={activity}
              busy={busy}
              onStart={() => startActivity(null, "graded_recall")}
              onResume={() => setScreen("learn")}
              onSetGoal={saveDailyGoal}
            />
          )}
          {screen === "learn" && progress && (
            <LearnScreen
              progress={progress}
              activity={activity}
              busy={busy}
              mode={lessonMode}
              selectedCategory={selectedCategory}
              onModeChange={setLessonMode}
              onCategoryChange={setSelectedCategory}
              onStart={() => startActivity(selectedCategory, lessonMode)}
              onResume={() => void refreshWorkspace()}
              onReveal={revealActivity}
              onAnswer={submitAnswer}
              onRate={rateActivity}
              onNext={nextActivity}
            />
          )}
          {screen === "review" && progress && (
            <ReviewScreen
              dueCount={progress.due_review_count}
              activity={activity}
              busy={busy}
              onStart={startReview}
              onReveal={revealActivity}
              onAnswer={submitAnswer}
              onRate={rateActivity}
              onNext={nextActivity}
            />
          )}
          {screen === "tutor" && (
            <TutorScreen
              messages={chatMessages}
              busy={busy}
              onSend={sendChat}
            />
          )}
          {screen === "profile" && profile && (
            <ProfileScreen
              profile={profile}
              progress={progress}
              localSession={api.isLocalSession()}
              onSignOut={() => void signOutLocally()}
                          handleChangePassword={handleChangePassword}
            />
          )}
          {screen === "flashcards" && (
            <FlashcardsScreen
              activity={activity}
              busy={busy}
              onReveal={revealActivity}
              onNext={nextActivity}
              onRate={rateActivity}
            />
          )}
        </motion.main>
      </AnimatePresence>

      <nav className="bottom-nav" aria-label="Main navigation">
        {navigation.map((item) => (
          <button
            className={`nav-item ${screen === item.page ? "nav-active" : ""}`}
            key={item.page}
            onClick={() => navigate(item.page)}
            aria-current={screen === item.page ? "page" : undefined}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={item.icon} />
            </svg>
            <span>{item.label}</span>
          </button>
        ))}
      </nav>
    </div>
  );
}

function HomeScreen({
  profile,
  progress,
  activity,
  busy,
  onStart,
  onResume,
  onSetGoal,
}: {
  profile: LearnerProfile;
  progress: LearningProgress;
  activity: ActivityResponse | null;
  busy: boolean;
  onStart: () => void;
  onResume: () => void;
  onSetGoal: (goal: number | null) => Promise<void>;
}) {
  return (
    <div className="screen-stack">
      <section className="welcome-row">
        <div>
          <span className="eyebrow">YOUR SPACE TO GROW</span>
          <h1>Guten Tag<span className="period">.</span></h1>
          <p>Small steps, real fluency.</p>
        </div>
        <div className="day-stamp" aria-label="Personal learning dashboard">
          <span>DE</span>
          <strong>B2</strong>
        </div>
      </section>

      <DailyGoalCard
        count={progress.today_exercise_count}
        goalValue={profile.preferences.daily_goal_exercises}
        busy={busy}
        onSave={onSetGoal}
      />

      <section className="next-step-card">
        <div className="next-step-copy">
          <span className="eyebrow">ADAPTIVE · PERSONALIZED</span>
          <h2>{activity?.exercise ? "Pick up where you left off" : "Your next step, chosen for you"}</h2>
          <p>
            {activity?.exercise
              ? `${activity.exercise.topic} · ${activity.exercise.cefr_level}`
              : "Your tutor uses your learning history to choose what will help most."}
          </p>
          <button className="button button-dark" onClick={activity ? onResume : onStart} disabled={busy}>
            {activity ? "Continue learning" : "Ask my tutor"}
            <span aria-hidden="true">↗</span>
          </button>
        </div>
        <div className="orbit-art" aria-hidden="true">
          <span className="orbit orbit-one" />
          <span className="orbit orbit-two" />
          <span className="orbit-core">Ü</span>
          <span className="orbit-spark">✳</span>
        </div>
      </section>

      <section className="stats-grid" aria-label="Learning statistics">
        <StatCard label="Completed · 30 days" value={progress.exercise_count.toString()} icon="↗" />
        <StatCard
          label="Average score"
          value={progress.exercise_count > 0 ? `${Math.round(progress.average_score * 100)}%` : "—"}
          icon="◌"
        />
        <StatCard label="Reviews due" value={progress.due_review_count.toString()} icon="⟳" />
      </section>

      <LearningPath progress={progress} goals={profile.goals} />
      <section className="home-footer-note">
        <span aria-hidden="true">✦</span>
        <p>Every recommendation is shaped by your own practice—not a fixed course.</p>
      </section>
    </div>
  );
}

function DailyGoalCard({
  count,
  goalValue,
  busy,
  onSave,
}: {
  count: number;
  goalValue: unknown;
  busy: boolean;
  onSave: (goal: number | null) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [input, setInput] = useState("");
  const goal =
    typeof goalValue === "number" && Number.isInteger(goalValue) && goalValue > 0
      ? goalValue
      : null;
  const progressPercent = goal ? Math.min(100, (count / goal) * 100) : 0;

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsed = Number(input);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 50) return;
    await onSave(parsed);
    setInput("");
    setEditing(false);
  };

  return (
    <section className="goal-card">
      <div className="goal-card-top">
        <div>
          <span className="eyebrow">DAILY PRACTICE</span>
          <h2>{goal ? `${count} of ${goal} exercises` : "Your pace, your goal"}</h2>
        </div>
        <span className="goal-counter">{count}<small>today</small></span>
      </div>
      {goal ? (
        <>
          <div
            className="goal-track"
            role="progressbar"
            aria-label="Daily exercise goal"
            aria-valuenow={Math.min(count, goal)}
            aria-valuemin={0}
            aria-valuemax={goal}
          >
            <motion.span
              initial={{ width: 0 }}
              animate={{ width: `${progressPercent}%` }}
              transition={{ duration: 0.6, ease: "easeOut" }}
            />
          </div>
          <div className="goal-bottom">
            <span>{count >= goal ? "Goal reached. Schön gemacht!" : `${goal - count} to go`}</span>
            <button className="text-button" onClick={() => setEditing(true)}>Edit goal</button>
          </div>
        </>
      ) : (
        <div className="goal-bottom">
          <span>No daily target set yet.</span>
          <button className="text-button" onClick={() => setEditing(true)}>Set a goal</button>
        </div>
      )}
      {editing && (
        <form className="goal-editor" onSubmit={(event) => void submit(event)}>
          <label>
            Exercises per day
            <input
              type="number"
              min="1"
              max="50"
              value={input}
              onChange={(event) => setInput(event.target.value)}
              placeholder="Choose 1–50"
              required
            />
          </label>
          <button className="button button-dark button-small" disabled={busy || !input}>Save</button>
          {goal && (
            <button
              className="text-button"
              type="button"
              onClick={async () => {
                await onSave(null);
                setEditing(false);
              }}
              disabled={busy}
            >
              Remove
            </button>
          )}
          <button className="text-button" type="button" onClick={() => setEditing(false)}>Cancel</button>
        </form>
      )}
    </section>
  );
}

function LearnScreen({
  progress,
  activity,
  busy,
  mode,
  selectedCategory,
  onModeChange,
  onCategoryChange,
  onStart,
  onResume,
  onReveal,
  onAnswer,
  onRate,
  onNext,
}: {
  progress: LearningProgress;
  activity: ActivityResponse | null;
  busy: boolean;
  mode: LearningMode;
  selectedCategory: Category | null;
  onModeChange: (mode: LearningMode) => void;
  onCategoryChange: (category: Category | null) => void;
  onStart: () => void;
  onResume: () => void;
  onReveal: () => void;
  onAnswer: (answer: string) => void;
  onRate: (rating: ReviewRating) => void;
  onNext: () => void;
}) {
  return (
    <div className="screen-stack">
      <PageHeading
        eyebrow="A PATH THAT MOVES WITH YOU"
        title="Learn"
        description="Your tutor adapts each next activity to your real practice and review history."
      />
      <LearningPath progress={progress} goals={[]} expanded />
      {activity?.exercise ? (
        <ActivityPanel
          activity={activity}
          busy={busy}
          onReveal={onReveal}
          onAnswer={onAnswer}
          onRate={onRate}
          onNext={onNext}
        />
      ) : (
        <section className="lesson-picker">
          <div className="section-heading">
            <span className="eyebrow">CHOOSE A STARTING POINT</span>
            <h2>Let the tutor lead</h2>
            <p>Categories are a focus, not a prewritten lesson sequence.</p>
          </div>
          <div className="category-grid">
            <button
              className={`category-chip ${selectedCategory === null ? "category-selected" : ""}`}
              onClick={() => onCategoryChange(null)}
            >
              <span className="category-glyph">✳</span>
              <span>AI-selected</span>
            </button>
            {categories.map((category) => (
              <button
                className={`category-chip ${selectedCategory === category.value ? "category-selected" : ""}`}
                key={category.value}
                onClick={() => onCategoryChange(category.value)}
              >
                <span className="category-glyph">{category.glyph}</span>
                <span>{category.label}</span>
              </button>
            ))}
          </div>
          <div className="mode-selector" role="group" aria-label="Learning format">
            <button
              className={mode === "graded_recall" ? "mode-active" : ""}
              onClick={() => onModeChange("graded_recall")}
            >
              <strong>Recall</strong><small>Try before seeing</small>
            </button>
            <button
              className={mode === "flashcard_reveal" ? "mode-active" : ""}
              onClick={() => onModeChange("flashcard_reveal")}
            >
              <strong>Flashcard</strong><small>Flip to reveal</small>
            </button>
          </div>
          <button className="button button-dark button-wide" onClick={onStart} disabled={busy}>
            {busy ? "Finding your next activity…" : "Build my next activity"}
            <span aria-hidden="true">↗</span>
          </button>
        </section>
      )}
      {activity?.action === "exercise" && !activity.exercise && (
        <button className="text-button" onClick={onResume}>Refresh activity</button>
      )}
    </div>
  );
}

function ReviewScreen({
  dueCount,
  activity,
  busy,
  onStart,
  onReveal,
  onAnswer,
  onRate,
  onNext,
}: {
  dueCount: number;
  activity: ActivityResponse | null;
  busy: boolean;
  onStart: () => void;
  onReveal: () => void;
  onAnswer: (answer: string) => void;
  onRate: (rating: ReviewRating) => void;
  onNext: () => void;
}) {
  return (
    <div className="screen-stack">
      <PageHeading
        eyebrow="SPACED REPETITION · FSRS"
        title="Review"
        description="Review what is due, then choose how well you remembered it."
      />
      <div className="review-summary">
        <div className="review-number">{dueCount}</div>
        <div><strong>{dueCount === 1 ? "card ready" : "cards ready"}</strong><p>Due according to your review schedule</p></div>
        <span className="review-icon" aria-hidden="true">⟳</span>
      </div>
      {activity?.exercise ? (
        <ActivityPanel
          activity={activity}
          busy={busy}
          onReveal={onReveal}
          onAnswer={onAnswer}
          onRate={onRate}
          onNext={onNext}
        />
      ) : (
        <section className="empty-panel">
          <span className="empty-orbit" aria-hidden="true">✳</span>
          <h2>{dueCount > 0 ? "Your next review is ready" : "All clear for now"}</h2>
          <p>
            {dueCount > 0
              ? "Start a due card when you’re ready."
              : "New due cards will appear here as your FSRS schedule updates."}
          </p>
          {dueCount > 0 && (
            <button className="button button-dark" onClick={onStart} disabled={busy}>
              {busy ? "Loading review…" : "Start a due review"}
            </button>
          )}
        </section>
      )}
    </div>
  );
}

function TutorScreen({
  messages,
  busy,
  onSend,
}: {
  messages: ChatMessage[];
  busy: boolean;
  onSend: (message: string) => Promise<void>;
}) {
  return (
    <div className="screen-stack tutor-screen">
      <PageHeading
        eyebrow="ALWAYS HERE, ALWAYS YOURS"
        title="AI Tutor"
        description="Bring a question, a sentence, or a topic you want to understand."
      />
      <ChatPanel messages={messages} busy={busy} onSend={onSend} />
    </div>
  );
}

function ProfileScreen({
  profile,
  progress,
  localSession,
  onSignOut,
  handleChangePassword,
}: {
  profile: LearnerProfile;
  progress: LearningProgress | null;
  localSession: boolean;
  onSignOut: () => void;
  handleChangePassword: () => void;
}) {
  return (
    <div className="screen-stack">
      <PageHeading
        eyebrow="YOUR LEARNING MEMORY"
        title="Profile"
        description="Evidence and preferences saved for your personal learning journey."
      />
      <section className="profile-card">
        <div className="profile-medallion" aria-hidden="true">Ü</div>
        <div>
          <span className="eyebrow">AUTHORIZED LEARNER</span>
          <h2>Deutsch B2</h2>
          <p className="muted">Private account · {progress?.exercise_count ?? 0} completed exercises</p>
        </div>
      </section>
      {localSession && (
        <>
          <button
            className="button button-quiet button-small"
            onClick={onSignOut}
          >
            Sign out
          </button>
          <button
            className="button button-primary button-small"
            onClick={handleChangePassword}
          >
            Change password
          </button>
        </>
      )}
      <ProfileList
        title="Your goals"
        empty="No goals saved yet. Tell your tutor what you’re working toward."
        items={profile.goals}
      />
      <section className="profile-section">
        <div className="section-heading">
          <span className="eyebrow">ESTIMATES FROM RECORDED EVIDENCE</span>
          <h2>Proficiency</h2>
        </div>
        {profile.proficiency_estimates.length ? (
          <div className="profile-list">
            {profile.proficiency_estimates.map((item) => (
              <div className="profile-list-row" key={item.skill}>
                <span>{item.skill}</span>
                <strong>{item.cefr_level}</strong>
                <small>{item.evidence_count} pieces of evidence</small>
              </div>
            ))}
          </div>
        ) : (
          <EmptyCopy>No proficiency estimate is available until there is enough recorded evidence.</EmptyCopy>
        )}
      </section>
      <ProfileList
        title="Recurring patterns"
        empty="Your tutor has not recorded recurring mistakes yet."
        items={profile.weaknesses.map((item) => `${item.topic}: ${item.description} · ${item.frequency}×`)}
      />
      <section className="profile-section">
        <div className="section-heading">
          <span className="eyebrow">LEARNING PREFERENCES</span>
          <h2>How you like to learn</h2>
        </div>
        {Object.keys(profile.preferences).length ? (
          <div className="preference-list">
            {Object.entries(profile.preferences).map(([key, value]) => (
              <div key={key}><span>{humanizeKey(key)}</span><strong>{String(value ?? "Not set")}</strong></div>
            ))}
          </div>
        ) : (
          <EmptyCopy>Your preferences will appear here as you set them.</EmptyCopy>
        )}
      </section>
    </div>
  );
}

function ProfileList({
  title,
  empty,
  items,
}: {
  title: string;
  empty: string;
  items: string[];
}) {
  return (
    <section className="profile-section">
      <div className="section-heading"><span className="eyebrow">PERSONALIZED</span><h2>{title}</h2></div>
      {items.length ? (
        <ul className="simple-list">{items.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul>
      ) : <EmptyCopy>{empty}</EmptyCopy>}
    </section>
  );
}

function LearningPath({
  progress,
  goals,
  expanded = false,
}: {
  progress: LearningProgress;
  goals: string[];
  expanded?: boolean;
}) {
  const topics = progress.topics.slice(0, expanded ? 8 : 4);
  return (
    <section className="path-section">
      <div className="section-heading">
        <div>
          <span className="eyebrow">YOUR LEARNING TRAIL</span>
          <h2>{expanded ? "Built from your real practice" : "A path of your own"}</h2>
        </div>
        <span className="path-spark" aria-hidden="true">✳</span>
      </div>
      {goals.length > 0 && (
        <p className="path-goal">Current focus: <strong>{goals[0]}</strong></p>
      )}
      {topics.length ? (
        <div className={`path-list ${expanded ? "path-expanded" : ""}`}>
          {topics.map((topic, index) => (
            <div className="path-node" key={topic.topic}>
              <div className="path-rail">
                <span className={`path-dot ${index === 0 ? "path-dot-active" : ""}`}>
                  {index === 0 ? "✦" : "✓"}
                </span>
                {index < topics.length - 1 && <span className="path-line" />}
              </div>
              <div className="path-node-content">
                <div className="path-node-title">
                  <strong>{topic.topic}</strong>
                  <span>{topic.exercise_count} {topic.exercise_count === 1 ? "exercise" : "exercises"}</span>
                </div>
                <div className="path-progress">
                  <span style={{ width: `${Math.round(topic.average_score * 100)}%` }} />
                </div>
                <small>{Math.round(topic.average_score * 100)}% average on recorded answers</small>
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="path-empty">
          <span aria-hidden="true">↳</span>
          <p>Your learning trail appears after your first completed activity.</p>
          <small>No topics or milestones have been invented for this profile.</small>
        </div>
      )}
    </section>
  );
}

function StatCard({ label, value, icon }: { label: string; value: string; icon: string }) {
  return (
    <div className="stat-card">
      <span className="stat-icon" aria-hidden="true">{icon}</span>
      <strong>{value}</strong>
      <small>{label}</small>
    </div>
  );
}

function PageHeading({
  eyebrow,
  title,
  description,
}: {
  eyebrow: string;
  title: string;
  description: string;
}) {
  return (
    <section className="page-heading">
      <span className="eyebrow">{eyebrow}</span>
      <h1>{title}<span className="period">.</span></h1>
      <p>{description}</p>
    </section>
  );
}

function LoadingScreen() {
  return (
    <div className="full-screen-state" role="status">
      <div className="loader-mark">L</div>
      <p>Opening your learning space…</p>
      <div className="loading-bars"><span /><span /><span /></div>
    </div>
  );
}

function AuthenticationScreen({
  message,
  onRetry,
  localAuthSetupRequired,
  onLocalAuth,
  busy = false,
}: {
  message: string;
  onRetry?: () => void;
  localAuthSetupRequired?: boolean | null;
  onLocalAuth?: (password: string) => Promise<void>;
  busy?: boolean;
}) {
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [formError, setFormError] = useState("");

  const submitLocalAuth = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!onLocalAuth) return;
    if (localAuthSetupRequired && password !== confirmation) {
      setFormError("The passwords do not match.");
      return;
    }
    setFormError("");
    void onLocalAuth(password).catch((error: unknown) => {
      setFormError(errorMessage(error));
    });
  };

  return (
    <div className="auth-screen">
      <div className="auth-brand"><span className="brand-mark">L</span><strong>LERNWERK</strong></div>
      <div className="auth-illustration" aria-hidden="true">
        <span className="auth-ring ring-a" /><span className="auth-ring ring-b" />
        <span className="auth-center">Ü</span><span className="auth-star">✳</span>
      </div>
      <span className="eyebrow">A PRIVATE LEARNING SPACE</span>
      <h1>Dein Deutsch,<br />dein nächster Schritt.</h1>
      <p>{message}</p>
      {onLocalAuth && localAuthSetupRequired !== null && localAuthSetupRequired !== undefined ? (
        <form className="local-auth-form" onSubmit={submitLocalAuth}>
          <label htmlFor="local-password">
            {localAuthSetupRequired ? "Create a password" : "Password"}
          </label>
          <input
            id="local-password"
            type="password"
            autoComplete={localAuthSetupRequired ? "new-password" : "current-password"}
            minLength={14}
            maxLength={128}
            value={password}
            onChange={(event) => setPassword(event.currentTarget.value)}
            required
            disabled={busy}
          />
          {localAuthSetupRequired && (
            <>
              <label htmlFor="local-password-confirm">Confirm password</label>
              <input
                id="local-password-confirm"
                type="password"
                autoComplete="new-password"
                minLength={14}
                maxLength={128}
                value={confirmation}
                onChange={(event) => setConfirmation(event.currentTarget.value)}
                required
                disabled={busy}
              />
              <small>Use 14–128 characters. This password stays on this device.</small>
            </>
          )}
          {formError && <p className="local-auth-error" role="alert">{formError}</p>}
          <button className="button button-dark auth-retry" type="submit" disabled={busy}>
            {busy
              ? "Signing in…"
              : localAuthSetupRequired
                ? "Create private account"
                : "Sign in"}
          </button>
        </form>
      ) : (
        <div className="auth-hint">
          <span aria-hidden="true">↗</span>
          <span>Open the Mini App from your authorized Telegram account. Your learning data stays private.</span>
        </div>
      )}
      {onRetry && (
        <button className="button button-dark auth-retry" onClick={onRetry} disabled={busy}>
          {busy ? "Reconnecting…" : "Try connection again"}
        </button>
      )}
    </div>
  );
}

function EmptyCopy({ children }: { children: string }) {
  return <p className="empty-copy">{children}</p>;
}

function errorMessage(error: unknown): string {
  if (error instanceof AuthenticationRequiredError) return error.message;
  if (error instanceof ApiError) return error.message;
  return "Something went wrong. Your saved learning data is safe; please try again.";
}

function humanizeKey(value: string): string {
  return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}


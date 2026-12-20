import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChoiceExercise } from "../components/exercises/ChoiceExercise";
import type { Answer } from "../components/exercises/common";
import { PairsExercise } from "../components/exercises/PairsExercise";
import { SentenceExercise } from "../components/exercises/SentenceExercise";
import { TypedExercise } from "../components/exercises/TypedExercise";
import { WordBankExercise } from "../components/exercises/WordBankExercise";
import { IntroCard, SpeakButton } from "../components/IntroCard";
import { checkPairs, checkTokens, checkTyped } from "../lib/answers";
import type { ExerciseItem, GradeResult, LessonState, Summary } from "../lib/api";
import { ApiError } from "../lib/api";
import { haptic } from "../lib/telegram";
import { ActionBar, ErrorBox, playUrl, ProgressBar, Spinner, useAnimations, useApi, useBackButton } from "../lib/ui";

const CHOICE = new Set(["mc_meaning", "mc_reverse", "cloze", "article", "listen_choice", "connector", "grammar", "matching"]);
const TYPED = new Set(["recall", "listen_type"]);
const LISTEN = new Set(["listen_choice", "listen_type"]);

/** Instant verdict from the data the server sent; null when only the server can judge. */
export function localVerdict(item: ExerciseItem, answer: Answer): boolean | null {
  const c = item.check;
  if (!c || answer.skip) return answer.skip ? false : null;
  if (c.answer !== undefined) return answer.choice === c.answer;
  if (c.accepted) return checkTyped(String(answer.text ?? ""), c.accepted, c.article ?? null).correct;
  if (c.target) return checkTokens((answer.tiles as string[]) ?? [], c.target);
  if (c.pairs) {
    const result = checkPairs((answer.attempts as string[][]) ?? [], c.pairs);
    return result ? result[0] : null;
  }
  return null;
}

function Prompt({ item }: { item: ExerciseItem }) {
  const api = useApi();
  const listen = LISTEN.has(item.type) && item.vocab_id !== null;
  return (
    <div className="prompt">
      {item.retry && <span className="badge badge-retry">Nochmal</span>}
      <p className="prompt-text">{item.prompt}</p>
      {listen ? (
        <SpeakButton big label="Nochmal anhören" onPlay={() => playUrl(api.vocabAudio(item.vocab_id!))} />
      ) : (
        item.word && <p className={`prompt-word ${item.word.length > 60 ? "prompt-long" : ""}`} lang="de">{item.word}</p>
      )}
      {item.type === "cloze" && item.hint && <p className="hint">{item.hint}</p>}
    </div>
  );
}

function FeedbackPanel({ verdict, result, pending }: { verdict: boolean | null; result: GradeResult | null; pending: boolean }) {
  const animate = useAnimations();
  if (result?.skipped) {
    return (
      <motion.div className="feedback feedback-neutral" initial={animate ? { y: "100%" } : false} animate={{ y: 0 }}>
        <strong>Übersprungen</strong>
        <p>{result.message}</p>
      </motion.div>
    );
  }
  const ok = verdict ?? result?.correct ?? false;
  return (
    <motion.div
      className={`feedback ${ok ? "feedback-ok" : "feedback-bad"}`}
      initial={animate ? { y: "100%" } : false}
      animate={{ y: 0 }}
      transition={animate ? { type: "spring", stiffness: 420, damping: 34 } : { duration: 0 }}
      role="status"
    >
      <strong>{ok ? (result?.rating === "hard" ? "Fast perfekt!" : "Richtig!") : "Nicht ganz."}</strong>
      {pending && <Spinner />}
      {result && !ok && result.expected && (
        <p>Richtig ist: <b lang="de">{result.expected}</b></p>
      )}
      {result?.corrected && <p>Korrektur: <b lang="de">{result.corrected}</b></p>}
      {result?.better && <p>Natürlicher: <span lang="de">{result.better}</span></p>}
      {result?.explanation && <p className="feedback-note">{result.explanation}</p>}
      {result?.note && result.note !== result.explanation && <p className="feedback-note">{result.note}</p>}
      {result && ok && (result.xp ?? 0) > 0 && <span className="xp-chip">+{result.xp} XP</span>}
    </motion.div>
  );
}

export function LessonScreen({ unit, lesson, onExit, onFinish }: {
  unit: string;
  lesson: number;
  onExit: () => void;
  onFinish: (summary: Summary) => void;
}) {
  const api = useApi();
  const animate = useAnimations();
  const [state, setState] = useState<LessonState | null>(null);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [phase, setPhase] = useState<"answer" | "checking" | "feedback">("answer");
  const [verdict, setVerdict] = useState<boolean | null>(null);
  const [result, setResult] = useState<GradeResult | null>(null);
  const [next, setNext] = useState<LessonState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const lastAnswer = useRef<Answer | null>(null);
  const nativeBack = useBackButton(onExit);

  const start = useCallback(() => {
    setError(null);
    api.startLesson(unit, lesson).then(setState).catch((e) => setError(String(e.message ?? e)));
  }, [api, unit, lesson]);
  useEffect(start, [start]);

  const item = state?.item ?? null;
  useEffect(() => {
    if (item?.kind === "exercise" && LISTEN.has(item.type) && item.vocab_id) playUrl(api.vocabAudio(item.vocab_id));
  }, [api, item]);

  const advance = (to: LessonState) => {
    if (to.summary) {
      onFinish(to.summary);
      return;
    }
    setState(to);
    setAnswer(null);
    setVerdict(null);
    setResult(null);
    setNext(null);
    setPhase("answer");
  };

  const check = async (ans: Answer | null = answer) => {
    if (!state || !item || !ans || phase !== "answer") return;
    lastAnswer.current = ans;
    setError(null);
    if (item.kind === "intro") {
      setPhase("checking");
      try {
        advance(await api.answer(state.run_id, item.id, {}));
      } catch (e) {
        setError((e as Error).message);
        setPhase("answer");
      }
      return;
    }
    const local = localVerdict(item, ans);
    setPhase("checking");
    if (local !== null) {
      setVerdict(local);
      haptic(local ? "success" : "error");
    }
    try {
      const response = await api.answer(state.run_id, item.id, ans);
      setNext(response);
      const graded = response.result ?? null;
      setResult(graded);
      if (graded && !graded.skipped && graded.correct !== undefined) {
        if (local === null) haptic(graded.correct ? "success" : "error");
        setVerdict(graded.correct); // the server's grade is authoritative
      }
      setPhase("feedback");
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        start(); // stale item (second tab / double tap): reload the lesson
        return;
      }
      setVerdict(null);
      setError((e as Error).message);
      setPhase("answer");
    }
  };

  if (error && !state) return <ErrorBox message={error} onRetry={start} />;
  if (!state || !item) return <div className="center"><Spinner /></div>;

  const isIntro = item.kind === "intro";
  const isPairs = item.kind === "exercise" && item.type === "pairs";
  const locked = phase !== "answer";
  const progress = (state.progress.done + (phase === "feedback" ? 1 : 0)) / Math.max(1, state.progress.total);

  let body = null;
  if (item.kind === "intro") body = <IntroCard item={item} />;
  else {
    const props = { item, locked, verdict, onAnswer: setAnswer, onSubmit: () => check() };
    if (CHOICE.has(item.type)) body = <ChoiceExercise {...props} />;
    else if (TYPED.has(item.type)) body = <TypedExercise {...props} />;
    else if (item.type === "wordbank") body = <WordBankExercise {...props} />;
    else if (item.type === "pairs") body = <PairsExercise {...props} onComplete={(a) => check(a)} />;
    else if (item.type === "sentence") body = <SentenceExercise {...props} />;
  }

  let actionText = "Prüfen";
  let actionEnabled = Boolean(answer);
  let tone: "primary" | "success" | "danger" = "primary";
  if (isIntro) {
    actionText = "Weiter";
    actionEnabled = true;
  } else if (phase === "feedback") {
    actionText = "Weiter";
    actionEnabled = true;
    tone = result?.skipped ? "primary" : verdict ? "success" : "danger";
  }

  return (
    <div className="lesson">
      <header className="lesson-top">
        {!nativeBack && (
          <button type="button" className="icon-btn" onClick={onExit} aria-label="Lektion beenden">✕</button>
        )}
        <ProgressBar value={progress} label="Fortschritt der Lektion" />
        {state.hearts !== null && (
          <span className="hearts" aria-label={`${state.hearts} Herzen`}>♥ {state.hearts}</span>
        )}
      </header>
      <AnimatePresence mode="wait" initial={false}>
        <motion.main
          key={item.id}
          className="lesson-body"
          initial={animate ? { opacity: 0, x: 48 } : false}
          animate={{ opacity: 1, x: 0 }}
          exit={animate ? { opacity: 0, x: -48 } : undefined}
          transition={{ duration: animate ? 0.22 : 0 }}
        >
          {item.kind === "exercise" && <Prompt item={item} />}
          {body}
          {!isIntro && phase === "answer" && !isPairs && (
            <button type="button" className="link-btn" onClick={() => check({ skip: true })}>
              Weiß ich nicht
            </button>
          )}
          {error && <ErrorBox message={error} onRetry={() => check(lastAnswer.current)} />}
        </motion.main>
      </AnimatePresence>
      {(phase === "feedback" || (phase === "checking" && verdict !== null)) && (
        <FeedbackPanel verdict={verdict} result={result} pending={phase === "checking"} />
      )}
      <ActionBar
        text={actionText}
        visible={!(isPairs && phase === "answer")}
        enabled={actionEnabled && phase !== "checking"}
        progress={phase === "checking" && verdict === null}
        tone={tone}
        onClick={() => (phase === "feedback" && next ? advance(next) : check(isIntro ? {} : answer))}
      />
    </div>
  );
}

import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import { ArticleTag, SpeakButton, WordDetails } from "../components/IntroCard";
import type { WordRow } from "../lib/api";
import { haptic } from "../lib/telegram";
import { ErrorBox, playUrl, Spinner, useAnimations, useApi } from "../lib/ui";

function WordItem({ word, onToggle }: { word: WordRow; onToggle: (w: WordRow) => void }) {
  const api = useApi();
  const animate = useAnimations();
  const [open, setOpen] = useState(false);
  const [more, setMore] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  return (
    <li className={`word ${open ? "is-open" : ""}`}>
      <div className="word-row">
        <button type="button" className="word-main" onClick={() => setOpen(!open)} aria-expanded={open}>
          <span className="word-de" lang="de"><ArticleTag article={word.article} /> {word.german}</span>
          <span className="muted">{word.meaning}</span>
        </button>
        <span className="stage-pill">{word.stage_name.split(" · ")[0]}</span>
        <button type="button" className={`star ${word.saved ? "is-on" : ""}`}
          aria-label={word.saved ? "Nicht mehr merken" : "Merken"} aria-pressed={word.saved}
          onClick={() => {
            haptic("light");
            onToggle(word);
          }}>★</button>
      </div>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div className="word-detail" initial={animate ? { opacity: 0, y: -6 } : false}
            animate={{ opacity: 1, y: 0 }} exit={animate ? { opacity: 0 } : undefined}>
            <blockquote className="example">
              <p lang="de">{word.example}</p>
              <footer>{word.translation}</footer>
              <SpeakButton onPlay={() => playUrl(api.vocabAudio(word.id))} />
            </blockquote>
            <WordDetails v={word} />
            {more ? <p className="explanation">{more}</p> : (
              <button type="button" className="btn btn-ghost" disabled={loading} onClick={() => {
                setLoading(true);
                api.explain(word.id).then((r) => setMore(r.text)).catch(() => setMore("Gerade nicht verfügbar."))
                  .finally(() => setLoading(false));
              }}>{loading ? "…" : "Mehr erfahren"}</button>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </li>
  );
}

export function WordsScreen() {
  const api = useApi();
  const [query, setQuery] = useState("");
  const [savedOnly, setSavedOnly] = useState(false);
  const [words, setWords] = useState<WordRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      api.words(query, savedOnly).then((r) => {
        setWords(r.words);
        setError(null);
      }).catch((e) => setError(e.message));
    }, 220);
    return () => clearTimeout(timer);
  }, [api, query, savedOnly]);

  const toggle = (word: WordRow) => {
    api.toggleSave(word.id).then(({ saved }) => {
      setWords((list) => (list ?? [])
        .map((w) => (w.id === word.id ? { ...w, saved } : w))
        .filter((w) => !savedOnly || w.saved));
    }).catch((e) => setError(e.message));
  };

  return (
    <div className="words-screen">
      <header className="screen-head">
        <h1>Wörter</h1>
        <div className="search">
          <input type="search" value={query} onChange={(e) => setQuery(e.target.value)}
            placeholder="Suchen (Deutsch oder Englisch)" aria-label="Wörter suchen" />
        </div>
        <div className="segmented" role="tablist">
          <button type="button" role="tab" aria-selected={!savedOnly} onClick={() => setSavedOnly(false)}>Alle</button>
          <button type="button" role="tab" aria-selected={savedOnly} onClick={() => setSavedOnly(true)}>★ Gemerkt</button>
        </div>
      </header>
      {error && <ErrorBox message={error} />}
      {!words ? <div className="center"><Spinner /></div> : words.length === 0 ? (
        <p className="muted center-text">{savedOnly ? "Noch keine gemerkten Wörter." : "Keine Wörter gefunden."}</p>
      ) : (
        <ul className="word-list">
          {words.map((w) => <WordItem key={w.id} word={w} onToggle={toggle} />)}
        </ul>
      )}
    </div>
  );
}

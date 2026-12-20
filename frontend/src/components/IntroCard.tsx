import type { IntroItem, Vocab } from "../lib/api";
import { playUrl, useApi } from "../lib/ui";

export function ArticleTag({ article }: { article: string | null }) {
  if (!article) return null;
  return <span className={`article article-${article}`}>{article}</span>;
}

export function SpeakButton({ onPlay, label = "Anhören", big = false }: {
  onPlay: () => void;
  label?: string;
  big?: boolean;
}) {
  return (
    <button type="button" className={`speak ${big ? "speak-big" : ""}`} onClick={onPlay} aria-label={label}>
      <svg viewBox="0 0 24 24" aria-hidden>
        <path d="M4 9v6h4l5 4V5L8 9H4z" fill="currentColor" />
        <path d="M16 8.5a4.5 4.5 0 0 1 0 7M18.5 6a8 8 0 0 1 0 12" stroke="currentColor"
          strokeWidth="1.8" fill="none" strokeLinecap="round" />
      </svg>
    </button>
  );
}

export function WordDetails({ v }: { v: Vocab }) {
  const rows: [string, string | null][] = [
    ["Plural", v.plural],
    ["Präpositionen", v.prepositions],
    ["Kasus", v.cases],
    ["Kollokation", v.collocation],
    ["Grammatik", v.grammar || null],
  ];
  return (
    <dl className="details">
      {rows.filter(([, value]) => value).map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function IntroCard({ item }: { item: IntroItem }) {
  const api = useApi();
  if (item.vocab) {
    const v = item.vocab;
    return (
      <div className="intro">
        <span className="badge badge-new">Neues Wort</span>
        <div className="intro-word">
          <ArticleTag article={v.article} />
          <h2>{v.german}</h2>
          <SpeakButton onPlay={() => playUrl(api.vocabAudio(v.id))} />
        </div>
        <p className="intro-meaning">{v.meaning}</p>
        <blockquote className="example">
          <p lang="de">{v.example}</p>
          <footer>{v.translation}</footer>
          <SpeakButton label="Beispiel anhören" onPlay={() => playUrl(api.exampleAudio(v.id))} />
        </blockquote>
        <WordDetails v={v} />
      </div>
    );
  }
  if (item.connector) {
    const c = item.connector;
    return (
      <div className="intro">
        <span className="badge badge-new">Konnektor</span>
        <div className="intro-word">
          <h2>{c.word.replace(" ... ", " … ")}</h2>
          {item.connector_index !== undefined && (
            <SpeakButton onPlay={() => playUrl(api.connectorAudio(item.connector_index!))} />
          )}
        </div>
        <p className="intro-meaning">{c.meaning}</p>
        <p className="chip">{c.kind}</p>
        <blockquote className="example">
          <p lang="de">{c.example}</p>
          <footer>{c.translation}</footer>
        </blockquote>
        {c.note && <p className="hint">{c.note}</p>}
      </div>
    );
  }
  const g = item.grammar!;
  return (
    <div className="intro">
      <span className="badge badge-new">Grammatik</span>
      <h2 className="intro-title">{g.title}</h2>
      <p className="grammar-text">{g.explanation}</p>
    </div>
  );
}

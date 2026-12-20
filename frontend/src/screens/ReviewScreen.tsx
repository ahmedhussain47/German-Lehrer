import { useEffect, useState } from "react";
import { FlashcardDeck } from "../components/Flashcards";
import { ApiError, type Card } from "../lib/api";
import { ErrorBox, playUrl, Spinner, useApi, usePrefs } from "../lib/ui";

export function ReviewScreen({ onChanged }: { onChanged: () => void }) {
  const api = useApi();
  const prefs = usePrefs();
  const [cards, setCards] = useState<Card[] | null>(null);
  const [due, setDue] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    setError(null);
    api.review().then((data) => {
      setCards(data.cards);
      setDue(data.due_count);
    }).catch((e) => setError(e.message));
  };
  useEffect(load, [api]);

  if (error) return <ErrorBox message={error} onRetry={load} />;
  if (!cards) return <div className="center"><Spinner /></div>;
  return (
    <div className="review-screen">
      <header className="screen-head">
        <h1>Wiederholen</h1>
        <p className="muted small">{due > 0 ? `${due} fällige Karten zuerst` : "Nichts fällig – freies Üben"}</p>
      </header>
      {cards.length === 0 ? (
        <div className="deck-empty">
          <p>Noch keine Wörter zum Wiederholen. Starte eine Lektion!</p>
        </div>
      ) : (
        <FlashcardDeck
          cards={cards}
          onRate={async (card, rating) => {
            const out = await api.rate(card.id, rating);
            onChanged();
            return out.undo_token;
          }}
          onUndo={async (token) => {
            try {
              await api.undo(token);
              onChanged();
              return true;
            } catch (e) {
              if (e instanceof ApiError && e.status === 410) return false;
              throw e;
            }
          }}
          onFlip={(card, toBack) => {
            if (toBack && prefs.audioOnFlip) playUrl(api.vocabAudio(card.id));
          }}
        />
      )}
    </div>
  );
}

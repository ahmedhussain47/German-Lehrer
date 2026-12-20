import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Card } from "../lib/api";
import { PrefsContext } from "../lib/ui";
import { FlashcardDeck, UNDO_MS } from "./Flashcards";

function card(id: number, german: string): Card {
  return {
    id, german, headword: `die ${german}`, article: "die", plural: null, meaning: `meaning ${id}`,
    category: "noun", topic: "Bildung", example: `Die ${german} ist da.`, translation: "It is there.",
    grammar: "", prepositions: null, cases: null, collocation: null, level: "B2",
    reason: "due", stage: 2, stage_name: "C · Geführte Übung",
  };
}

const CARDS = [card(1, "Entscheidung"), card(2, "Anforderung"), card(3, "Bewerbung")];

function setup(animations = true) {
  const onRate = vi.fn(async (_c: Card, rating: string) => `token-${rating}`);
  const onUndo = vi.fn(async () => true);
  const onFlip = vi.fn();
  render(
    <PrefsContext.Provider value={{ animations, audioOnFlip: true }}>
      <FlashcardDeck cards={CARDS} onRate={onRate} onUndo={onUndo} onFlip={onFlip} />
    </PrefsContext.Provider>,
  );
  return { onRate, onUndo, onFlip };
}

function drag(dx: number, dy: number) {
  const el = screen.getByTestId("swipe-card");
  fireEvent.pointerDown(el, { clientX: 100, clientY: 100, pointerId: 1 });
  fireEvent.pointerMove(el, { clientX: 100 + dx / 2, clientY: 100 + dy / 2, pointerId: 1 });
  fireEvent.pointerMove(el, { clientX: 100 + dx, clientY: 100 + dy, pointerId: 1 });
  fireEvent.pointerUp(el, { clientX: 100 + dx, clientY: 100 + dy, pointerId: 1 });
}

function topWord(): string {
  return screen.getByTestId("swipe-card").getAttribute("aria-label")!.split(".")[0];
}

describe("FlashcardDeck", () => {
  beforeEach(() => {
    window.Telegram = undefined;
  });

  it("buttons give all four FSRS ratings without swiping", async () => {
    const { onRate } = setup();
    for (const label of ["Nochmal", "Schwer", "Gut"]) {
      fireEvent.click(screen.getByRole("button", { name: label }));
    }
    expect(onRate.mock.calls.map((c) => [c[0].id, c[1]])).toEqual([[1, "again"], [2, "hard"], [3, "good"]]);
    expect(screen.getByRole("button", { name: "Leicht" })).toBeDisabled(); // deck finished
  });

  it("swipe right = Good, left = Again, up = Easy", () => {
    const { onRate } = setup();
    drag(180, 5);
    expect(onRate).toHaveBeenLastCalledWith(CARDS[0], "good");
    drag(-180, 0);
    expect(onRate).toHaveBeenLastCalledWith(CARDS[1], "again");
    drag(10, -200);
    expect(onRate).toHaveBeenLastCalledWith(CARDS[2], "easy");
  });

  it("a short drag springs back without rating", () => {
    const { onRate } = setup();
    drag(60, 0);
    expect(onRate).not.toHaveBeenCalled();
    expect(topWord()).toBe("die Entscheidung");
  });

  it("shows the rating hint while dragging past the threshold", () => {
    setup();
    const el = screen.getByTestId("swipe-card");
    fireEvent.pointerDown(el, { clientX: 0, clientY: 0, pointerId: 1 });
    fireEvent.pointerMove(el, { clientX: -150, clientY: 0, pointerId: 1 });
    expect(screen.getByText("Nochmal", { selector: ".swipe-label" })).toBeInTheDocument();
    fireEvent.pointerMove(el, { clientX: -40, clientY: 0, pointerId: 1 });
    expect(screen.queryByText("Nochmal", { selector: ".swipe-label" })).toBeNull();
  });

  it("tap flips the card", () => {
    const { onFlip, onRate } = setup();
    drag(2, 1);
    expect(onFlip).toHaveBeenCalledWith(CARDS[0], true);
    expect(onRate).not.toHaveBeenCalled();
  });

  it("undo brings the last card back", async () => {
    const { onUndo } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Gut" }));
    await waitFor(() => expect(topWord()).toBe("die Anforderung"));
    fireEvent.click(screen.getByRole("button", { name: "Rückgängig" }));
    await waitFor(() => expect(onUndo).toHaveBeenCalledWith("token-good"));
    await waitFor(() => expect(topWord()).toBe("die Entscheidung"));
  });

  it("undo is offered only for a few seconds", async () => {
    vi.useFakeTimers();
    try {
      setup();
      fireEvent.click(screen.getByRole("button", { name: "Gut" }));
      expect(screen.getByRole("button", { name: "Rückgängig" })).toBeInTheDocument();
      await act(async () => {
        vi.advanceTimersByTime(UNDO_MS + 50);
      });
      await act(async () => {
        vi.advanceTimersByTime(1000); // exit animation
      });
      expect(screen.queryByRole("button", { name: "Rückgängig" })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("works with animations off (reduced motion): rating is immediate", () => {
    const { onRate } = setup(false);
    drag(-200, 0);
    expect(onRate).toHaveBeenCalledWith(CARDS[0], "again");
    expect(topWord()).toBe("die Anforderung");
    fireEvent.click(screen.getByRole("button", { name: "Leicht" }));
    expect(onRate).toHaveBeenLastCalledWith(CARDS[1], "easy");
  });
});

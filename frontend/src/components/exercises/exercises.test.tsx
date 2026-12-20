import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ExerciseItem } from "../../lib/api";
import { ChoiceExercise } from "./ChoiceExercise";
import { PairsExercise } from "./PairsExercise";
import { TypedExercise } from "./TypedExercise";
import { WordBankExercise } from "./WordBankExercise";

function item(overrides: Partial<ExerciseItem>): ExerciseItem {
  return {
    id: "e1", kind: "exercise", type: "mc_meaning", vocab_id: 1, prompt: "Was bedeutet das?",
    word: "die Entscheidung", hint: "", audio_text: null, retry: false, ...overrides,
  };
}

describe("ChoiceExercise", () => {
  const choice = item({ options: ["the decision", "the approach", "the salary"], check: { answer: 0 } });

  it("reports the chosen option", async () => {
    const onAnswer = vi.fn();
    render(<ChoiceExercise item={choice} locked={false} verdict={null} onAnswer={onAnswer} />);
    await userEvent.click(screen.getByRole("radio", { name: /the approach/ }));
    expect(onAnswer).toHaveBeenLastCalledWith({ choice: 1 });
    expect(screen.getByRole("radio", { name: /the approach/ })).toHaveAttribute("aria-checked", "true");
  });

  it("shows wrong selection and the right answer after checking", async () => {
    const { rerender } = render(<ChoiceExercise item={choice} locked={false} verdict={null} onAnswer={() => {}} />);
    await userEvent.click(screen.getByRole("radio", { name: /the salary/ }));
    rerender(<ChoiceExercise item={choice} locked verdict={false} onAnswer={() => {}} />);
    expect(screen.getByRole("radio", { name: /the salary/ })).toHaveClass("is-wrong");
    expect(screen.getByRole("radio", { name: /the decision/ })).toHaveClass("is-answer");
    expect(screen.getByRole("radio", { name: /the decision/ })).toBeDisabled();
  });

  it("marks a correct choice", async () => {
    const { rerender } = render(<ChoiceExercise item={choice} locked={false} verdict={null} onAnswer={() => {}} />);
    await userEvent.click(screen.getByRole("radio", { name: /the decision/ }));
    rerender(<ChoiceExercise item={choice} locked verdict onAnswer={() => {}} />);
    expect(screen.getByRole("radio", { name: /the decision/ })).toHaveClass("is-correct");
  });
});

describe("TypedExercise", () => {
  const typed = item({ type: "recall", check: { accepted: ["prüfung"], article: "die" }, hint: "die P…" });

  it("types with the umlaut keys and submits on Enter", async () => {
    const onAnswer = vi.fn();
    const onSubmit = vi.fn();
    render(<TypedExercise item={typed} locked={false} verdict={null} onAnswer={onAnswer} onSubmit={onSubmit} />);
    const input = screen.getByRole("textbox", { name: "Deine Antwort" });
    await userEvent.type(input, "Pr");
    await userEvent.click(screen.getByRole("button", { name: "ü" }));
    await userEvent.type(input, "fung{Enter}");
    expect(onAnswer).toHaveBeenLastCalledWith({ text: "Prüfung" });
    expect(onSubmit).toHaveBeenCalled();
  });

  it("empty input is not an answer", async () => {
    const onAnswer = vi.fn();
    render(<TypedExercise item={typed} locked={false} verdict={null} onAnswer={onAnswer} />);
    await userEvent.type(screen.getByRole("textbox"), " ");
    expect(onAnswer).toHaveBeenLastCalledWith(null);
  });
});

describe("WordBankExercise", () => {
  it("builds the sentence in tap order and can put tiles back", async () => {
    const bank = item({ type: "wordbank", tiles: ["müssen", "Wir", "lösen", "das", "Haus"],
      check: { target: ["Wir", "müssen", "das", "lösen"] } });
    const onAnswer = vi.fn();
    render(<WordBankExercise item={bank} locked={false} verdict={null} onAnswer={onAnswer} />);
    for (const word of ["Wir", "müssen", "Haus"]) {
      await userEvent.click(screen.getByRole("button", { name: word }));
    }
    expect(onAnswer).toHaveBeenLastCalledWith({ tiles: ["Wir", "müssen", "Haus"] });
    await userEvent.click(screen.getByRole("button", { name: "Haus" })); // placed tile goes back
    await userEvent.click(screen.getByRole("button", { name: "das" }));
    await userEvent.click(screen.getByRole("button", { name: "lösen" }));
    expect(onAnswer).toHaveBeenLastCalledWith({ tiles: ["Wir", "müssen", "das", "lösen"] });
  });
});

describe("PairsExercise", () => {
  it("gives instant feedback and submits every attempt when all pairs match", async () => {
    const pairs = item({
      type: "pairs",
      left: [{ id: "l1", text: "der Ansatz" }, { id: "l2", text: "das Gehalt" }],
      right: [{ id: "r2", text: "the salary" }, { id: "r1", text: "the approach" }],
      check: { pairs: { l1: "r1", l2: "r2" } },
    });
    const onComplete = vi.fn();
    render(<PairsExercise item={pairs} locked={false} verdict={null} onAnswer={() => {}} onComplete={onComplete} />);
    fireEvent.click(screen.getByRole("button", { name: "der Ansatz" }));
    fireEvent.click(screen.getByRole("button", { name: "the salary" })); // wrong
    expect(screen.getByRole("button", { name: "der Ansatz" })).not.toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "der Ansatz" }));
    fireEvent.click(screen.getByRole("button", { name: "the approach" }));
    expect(screen.getByRole("button", { name: "der Ansatz" })).toBeDisabled(); // matched
    fireEvent.click(screen.getByRole("button", { name: "the salary" })); // right side first also works
    fireEvent.click(screen.getByRole("button", { name: "das Gehalt" }));
    expect(onComplete).toHaveBeenCalledWith({ attempts: [["l1", "r2"], ["l1", "r1"], ["l2", "r2"]] });
  });
});

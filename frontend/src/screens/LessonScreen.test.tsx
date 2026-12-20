import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { Api, ExerciseItem, LessonState, Summary } from "../lib/api";
import { ApiError } from "../lib/api";
import { ApiContext, PrefsContext } from "../lib/ui";
import { LessonScreen, localVerdict } from "./LessonScreen";

const VOCAB = {
  id: 7, german: "Entscheidung", headword: "die Entscheidung", article: "die", plural: "Entscheidungen",
  meaning: "the decision", category: "noun", topic: "Bildung", example: "Die Entscheidung fällt schwer.",
  translation: "The decision is hard.", grammar: "", prepositions: null, cases: null, collocation: null, level: "B2",
};

const CHOICE: ExerciseItem = {
  id: "ex1", kind: "exercise", type: "mc_meaning", vocab_id: 7, prompt: "Was bedeutet das?",
  word: "die Entscheidung", hint: "", audio_text: null, retry: false,
  options: ["the approach", "the decision", "the salary"], check: { answer: 1 },
};

const SUMMARY: Summary = {
  status: "completed", xp: 25, perfect: true, accuracy: 1, answered: 1,
  words: [{ id: 7, headword: "die Entscheidung", meaning: "the decision", stage: 2, stage_name: "C · Geführte Übung" }],
  mistakes: [], streak: { current: 3, new_record: true, increased: true }, daily_xp: 25, daily_goal: 30,
};

function state(partial: Partial<LessonState>): LessonState {
  return { run_id: "run1", unit: "education", lesson: 0, status: "active", hearts: null,
    progress: { done: 0, total: 2 }, item: null, ...partial };
}

function mockApi(overrides: Partial<Api> = {}): Api {
  return {
    startLesson: vi.fn(async () => state({ item: { id: "i1", kind: "intro", type: "intro", vocab: VOCAB } })),
    answer: vi.fn(),
    vocabAudio: vi.fn(() => new Promise<string>(() => {})),
    exampleAudio: vi.fn(() => new Promise<string>(() => {})),
    ...overrides,
  } as unknown as Api;
}

function renderLesson(api: Api, onFinish = vi.fn()) {
  render(
    <ApiContext.Provider value={api}>
      <PrefsContext.Provider value={{ animations: false, audioOnFlip: false }}>
        <LessonScreen unit="education" lesson={0} onExit={() => {}} onFinish={onFinish} />
      </PrefsContext.Provider>
    </ApiContext.Provider>,
  );
  return onFinish;
}

describe("LessonScreen", () => {
  it("teaches, checks with instant feedback, and finishes with a summary", async () => {
    const answer = vi.fn()
      .mockResolvedValueOnce(state({ item: CHOICE, progress: { done: 1, total: 2 } }))
      .mockResolvedValueOnce(state({
        status: "completed", item: null, progress: { done: 2, total: 2 }, summary: SUMMARY,
        result: { kind: "exercise", correct: true, expected: "the decision", xp: 10, explanation: "" },
      }));
    const onFinish = renderLesson(mockApi({ answer }));

    expect(await screen.findByRole("heading", { name: "Entscheidung" })).toBeInTheDocument();
    expect(screen.getByText("the decision")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(answer).toHaveBeenNthCalledWith(1, "run1", "i1", {});

    const check = await screen.findByRole("button", { name: "Prüfen" });
    expect(check).toBeDisabled(); // nothing chosen yet
    await userEvent.click(screen.getByRole("radio", { name: /the decision/ }));
    await userEvent.click(screen.getByRole("button", { name: "Prüfen" }));
    expect(answer).toHaveBeenNthCalledWith(2, "run1", "ex1", { choice: 1 });
    expect(await screen.findByText("Richtig!")).toBeInTheDocument();
    expect(screen.getByText("+10 XP")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(onFinish).toHaveBeenCalledWith(SUMMARY);
  });

  it("shows the right answer when wrong", async () => {
    const answer = vi.fn().mockResolvedValueOnce(state({
      item: CHOICE, progress: { done: 1, total: 3 },
      result: { kind: "exercise", correct: false, expected: "the decision", explanation: "Entscheidung = decision" },
    }));
    const api = mockApi({ startLesson: vi.fn(async () => state({ item: CHOICE })), answer });
    renderLesson(api);
    await userEvent.click(await screen.findByRole("radio", { name: /the salary/ }));
    await userEvent.click(screen.getByRole("button", { name: "Prüfen" }));
    expect(await screen.findByText("Nicht ganz.")).toBeInTheDocument();
    expect(screen.getByText("the decision", { selector: "b" })).toBeInTheDocument();
    expect(screen.getByText("Entscheidung = decision")).toBeInTheDocument();
  });

  it("'Weiß ich nicht' sends a skip", async () => {
    const answer = vi.fn().mockResolvedValueOnce(state({
      item: CHOICE, result: { kind: "exercise", correct: false, expected: "the decision" },
    }));
    renderLesson(mockApi({ startLesson: vi.fn(async () => state({ item: CHOICE })), answer }));
    await userEvent.click(await screen.findByRole("button", { name: "Weiß ich nicht" }));
    expect(answer).toHaveBeenCalledWith("run1", "ex1", { skip: true });
  });

  it("local verdict mirrors the server rules", () => {
    expect(localVerdict(CHOICE, { choice: 1 })).toBe(true);
    expect(localVerdict(CHOICE, { choice: 0 })).toBe(false);
    const typed = { ...CHOICE, type: "recall", check: { accepted: ["entscheidung"], article: "die" } };
    expect(localVerdict(typed, { text: "Entscheidunk" })).toBe(true);
    expect(localVerdict({ ...CHOICE, type: "sentence", check: undefined }, { text: "Hallo" })).toBeNull();
  });
});

describe("App", () => {
  it("asks to open the app in Telegram when unauthorized", async () => {
    const api = { bootstrap: vi.fn(async () => { throw new ApiError(401, "missing Telegram initData"); }) };
    render(<App api={api as unknown as Api} />);
    expect(await screen.findByText(/über den Bot in Telegram/)).toBeInTheDocument();
  });

  it("loads the path after bootstrap", async () => {
    const api = {
      bootstrap: vi.fn(async () => ({
        user: { first_name: "Ahmed", dev: true },
        settings: { animations: false, audio_on_flip: true, daily_xp_goal: 30 },
        topics: [], xp: { today: 10, goal: 30 },
        streak: { current: 2, studied_today: true, frozen_days: [], freeze_available: true, best: 2 },
        due: 3, ai_available: false,
      })),
      path: vi.fn(async () => ({ units: [{
        key: "education", title: "Bildung", subtitle: "Bildung", icon: "🎓", kind: "vocab", completed: 0,
        current: true, lessons: [
          { index: 0, title: "Entscheidung …", words: 4, done: false, strength: 0, state: "current" },
          { index: 1, title: "Bewerbung", words: 2, done: false, strength: 0, state: "locked" },
        ],
      }] })),
    };
    render(<App api={api as unknown as Api} />);
    expect(await screen.findByRole("button", { name: /Lektion 1: Entscheidung/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Lektion 2: Bewerbung.*Gesperrt/ })).toBeDisabled();
    await waitFor(() => expect(screen.getByText("10/30 XP heute")).toBeInTheDocument());
    expect(screen.getByLabelText("2 Tage in Folge")).toBeInTheDocument();
  });
});

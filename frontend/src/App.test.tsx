import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  AuthenticationRequiredError,
  LocalAuthenticationRequiredError,
} from "./api";
import { App } from "./App";
import type { LearningApi } from "./api";
import type {
  ActivityResponse,
  ChatResponse,
  EvaluationResponse,
  LearningProgress,
  LearnerProfile,
} from "./types";

const emptyProfile: LearnerProfile = {
  user_id: "145678",
  goals: [],
  preferences: {},
  observations: [],
  proficiency_estimates: [],
  weaknesses: [],
};

const emptyProgress: LearningProgress = {
  period_days: 30,
  exercise_count: 0,
  today_exercise_count: 0,
  average_score: 0,
  successful_count: 0,
  due_review_count: 0,
  topics: [],
};

const noActivity: ActivityResponse = {
  action: "conversation",
  message: "No activity",
  activity_id: null,
  presentation_id: null,
  revision: null,
  state: null,
  mode: null,
  exercise: null,
  revealed_exercise: null,
  evaluation: null,
  run_status: null,
};

const flashcardActivity: ActivityResponse = {
  action: "exercise",
  message: "Ready",
  activity_id: "session-1",
  presentation_id: "presentation-1",
  revision: 0,
  state: "awaiting_reveal",
  mode: "flashcard_reveal",
  exercise: {
    id: "card-1",
    category: "vocabulary",
    exercise_type: "german_to_english",
    cefr_level: "B2",
    topic: "Environment",
    question: "Translate umweltfreundlich.",
    multiple_choice_options: [],
    tags: [],
    sentence_builder_tokens: [],
  },
  revealed_exercise: null,
  evaluation: null,
  run_status: null,
};

const revealedActivity: ActivityResponse = {
  ...flashcardActivity,
  state: "revealed",
  revision: 1,
  revealed_exercise: {
    ...flashcardActivity.exercise!,
    correct_answer: "environmentally friendly",
    accepted_answers: ["eco-friendly"],
    english_translation: "environmentally friendly",
    german_example_sentence: "Er fährt ein umweltfreundliches Auto.",
    english_example_translation: "He drives an environmentally friendly car.",
    explanation: "The adjective describes something that protects nature.",
    article: null,
    plural: null,
    grammatical_details: ["Adjective ending agrees with the noun."],
    synonyms: ["ökologisch"],
    collocations: ["umweltfreundliche Verpackung"],
    pronunciation: "umweltfreundlich",
  },
};

const evaluation: EvaluationResponse = {
  action: "exercise",
  message: "Correct. The adjective takes the ending -es before Auto.",
  event_id: "event-1",
  learner_answer: "das umweltfreundliche Auto",
  correction: "das umweltfreundliche Auto",
  score: 1,
  revision: 1,
  state: "evaluated",
  follow_up: null,
};

function makeApi(overrides: Partial<LearningApi> = {}): LearningApi {
  return {
    initialize: vi.fn(async () => undefined),
    setupLocalPassword: vi.fn(async () => undefined),
    loginLocal: vi.fn(async () => undefined),
    resetLocalPassword: vi.fn(async () => undefined),
    isLocalSession: vi.fn(() => false),
    logout: vi.fn(async () => undefined),
    getProfile: vi.fn(async () => emptyProfile),
    getProgress: vi.fn(async () => emptyProgress),
    getActivity: vi.fn(async () => noActivity),
    getChatHistory: vi.fn(async () => []),
    startActivity: vi.fn(async () => flashcardActivity),
    startReview: vi.fn(async () => flashcardActivity),
    reveal: vi.fn(async () => revealedActivity),
    answer: vi.fn(async () => evaluation),
    rate: vi.fn(async () => ({ ...revealedActivity, state: "rated", revision: 2 })),
    sendMessage: vi.fn(async (): Promise<ChatResponse> => ({
      action: "conversation",
      message: "Gern! Lass uns das genauer ansehen.",
      run_status: "completed",
    })),
    setDailyGoal: vi.fn(async () => undefined),
    ...overrides,
  };
}

describe("Mini App learning experience", () => {
  it("shows truthful empty states rather than inventing progress or lessons", async () => {
    render(<App api={makeApi()} />);

    expect(await screen.findByText("No daily target set yet.")).toBeInTheDocument();
    expect(screen.getByText("Your learning trail appears after your first completed activity.")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();
    expect(screen.queryByText(/streak/i)).not.toBeInTheDocument();
  });

  it("keeps flashcard answers hidden until an explicit reveal", async () => {
    const api = makeApi();
    const user = userEvent.setup();
    render(<App api={api} />);

    await user.click(await screen.findByRole("button", { name: "Learn" }));
    await screen.findByRole("heading", { name: /Learn/ });
        await user.click(screen.getByText("Flashcard").closest("button")!);
    await user.click(screen.getByRole("button", { name: "Build my next activity" }));
    expect(await screen.findByText("Translate umweltfreundlich.")).toBeInTheDocument();
    expect(screen.queryByText("environmentally friendly")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Reveal the other side" }));
    expect(await screen.findAllByText("environmentally friendly")).toHaveLength(2);
    expect(screen.getByText("Adjective ending agrees with the noun.")).toBeInTheDocument();
    expect(api.reveal).toHaveBeenCalledWith("session-1", 0);
  });

  it("evaluates a response, shows AI feedback, and records an FSRS rating", async () => {
    const quizActivity: ActivityResponse = {
      ...flashcardActivity,
      mode: "graded_recall",
      state: "awaiting_answer",
      exercise: {
        ...flashcardActivity.exercise!,
        exercise_type: "multiple_choice",
        question: "Choose the correct adjective ending.",
        multiple_choice_options: ["umweltfreundliche", "umweltfreundlichen"],
      },
    };
    const api = makeApi({
      startActivity: vi.fn(async () => quizActivity),
    });
    const user = userEvent.setup();
    render(<App api={api} />);

    await user.click(await screen.findByRole("button", { name: "Learn" }));
    await screen.findByRole("heading", { name: /Learn/ });
    await user.click(screen.getByRole("button", { name: "Build my next activity" }));
    await user.click(await screen.findByRole("button", { name: /umweltfreundliche$/ }));
    await user.click(screen.getByRole("button", { name: /Check answer/ }));

    expect(await screen.findByText("Sehr gut!")).toBeInTheDocument();
    expect(screen.getByText("Correct. The adjective takes the ending -es before Auto.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Good" }));
    await waitFor(() => expect(api.rate).toHaveBeenCalledWith("session-1", 1, "good"));
    expect(await screen.findByText("Review saved to your learning history.")).toBeInTheDocument();
  });

  it("lets a learner set a goal that is persisted by the API", async () => {
    let dailyGoal = 4;
    const api = makeApi({
      setDailyGoal: vi.fn(async (goal: number | null) => {
        dailyGoal = goal ?? 0;
      }),
      getProfile: vi.fn(async () => ({
        ...emptyProfile,
        preferences: { daily_goal_exercises: dailyGoal },
      })),
    });
    const user = userEvent.setup();
    render(<App api={api} />);

    await user.click(await screen.findByRole("button", { name: "Edit goal" }));
    await user.type(screen.getByLabelText("Exercises per day"), "6");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(api.setDailyGoal).toHaveBeenCalledWith(6));
    expect(await screen.findByText("0 of 6 exercises")).toBeInTheDocument();
  });

  it("blocks data access when Telegram authentication is unavailable", async () => {
    render(
      <App
        api={makeApi({
          initialize: vi.fn(async () => {
            throw new AuthenticationRequiredError();
          }),
        })}
      />,
    );

    expect(await screen.findByText(/Open this learning space from your authorized Telegram account/)).toBeInTheDocument();
    expect(screen.queryByText("Completed · 30 days")).not.toBeInTheDocument();
  });

  it("sets up a local password, loads the workspace, and allows sign-out", async () => {
    const api = makeApi({
      initialize: vi.fn(async () => {
        throw new LocalAuthenticationRequiredError(true);
      }),
      isLocalSession: vi.fn(() => true),
    });
    const user = userEvent.setup();
    render(<App api={api} />);

    await user.type(
      await screen.findByLabelText("Create a password"),
      "correct horse battery staple",
    );
    await user.type(
      screen.getByLabelText("Confirm password"),
      "correct horse battery staple",
    );
    await user.click(screen.getByRole("button", { name: "Create private account" }));

    expect(await screen.findByText("No daily target set yet.")).toBeInTheDocument();
    expect(api.setupLocalPassword).toHaveBeenCalledWith(
      "correct horse battery staple",
    );

    await user.click(screen.getByRole("button", { name: "Profile" }));
    await user.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByLabelText("Password")).toBeInTheDocument();
    expect(api.logout).toHaveBeenCalledOnce();
  });
});

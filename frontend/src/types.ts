export type Category =
  | "vocabulary"
  | "expressions_collocations"
  | "grammar"
  | "verbs_with_prepositions"
  | "connectors"
  | "b2_exam_topics";

export type ExerciseType =
  | "german_to_english"
  | "english_to_german"
  | "fill_in_the_blank"
  | "multiple_choice"
  | "open_ended"
  | "sentence_builder";

export type LearningMode = "graded_recall" | "flashcard_reveal";
export type ReviewRating = "again" | "hard" | "good" | "easy";
export type AgentAction = "exercise" | "conversation" | "technical_failure";

export interface ExerciseCard {
  id: string;
  category: Category;
  exercise_type: ExerciseType;
  cefr_level: string;
  topic: string;
  question: string;
  multiple_choice_options: string[];
  tags: string[];
  sentence_builder_tokens: string[];
}

export interface RevealedExercise extends ExerciseCard {
  correct_answer: string;
  accepted_answers: string[];
  english_translation: string | null;
  german_example_sentence: string;
  english_example_translation: string;
  explanation: string;
  article: string | null;
  plural: string | null;
  grammatical_details: string[];
  synonyms: string[];
  collocations: string[];
  pronunciation: string | null;
}

export interface EvaluationResponse {
  action: AgentAction;
  message: string;
  event_id: string;
  learner_answer: string;
  correction: string;
  score: number;
  revision: number;
  state: string;
  follow_up: ExerciseCard | null;
}

export interface ActivityResponse {
  action: AgentAction;
  message: string;
  activity_id: string | null;
  presentation_id: string | null;
  revision: number | null;
  state: string | null;
  mode: LearningMode | null;
  exercise: ExerciseCard | null;
  revealed_exercise: RevealedExercise | null;
  evaluation: EvaluationResponse | null;
  run_status: string | null;
}

export interface LearnerProfile {
  user_id: string;
  goals: string[];
  preferences: Record<string, unknown>;
  observations: Array<Record<string, unknown>>;
  proficiency_estimates: Array<{
    skill: string;
    cefr_level: string;
    confidence: number;
    evidence_count: number;
    evidence_summary: string;
  }>;
  weaknesses: Array<{
    key: string;
    topic: string;
    description: string;
    frequency: number;
    last_occurrence: string;
  }>;
}

export interface LearningProgress {
  period_days: number;
  exercise_count: number;
  today_exercise_count: number;
  average_score: number;
  successful_count: number;
  due_review_count: number;
  topics: Array<{
    topic: string;
    exercise_count: number;
    average_score: number;
  }>;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface ChatResponse {
  action: AgentAction;
  message: string;
  run_status: string;
}

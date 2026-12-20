// API client. The frontend only knows the API's public URL (VITE_API_BASE_URL); the
// Telegram initData is sent with every request and validated by the server.

import { initData } from "./telegram";

export interface Vocab {
  id: number;
  german: string;
  headword: string;
  article: string | null;
  plural: string | null;
  meaning: string;
  category: string;
  topic: string;
  example: string;
  translation: string;
  grammar: string;
  prepositions: string | null;
  cases: string | null;
  collocation: string | null;
  level: string;
}

export interface IntroItem {
  id: string;
  kind: "intro";
  type: "intro" | "intro_connector" | "intro_grammar";
  vocab?: Vocab;
  connector?: { word: string; meaning: string; kind: string; note: string; example: string; translation: string };
  connector_index?: number;
  grammar?: { title: string; explanation: string };
  audio_text?: string;
}

export interface ExerciseItem {
  id: string;
  kind: "exercise";
  type: string;
  vocab_id: number | null;
  prompt: string;
  word: string;
  hint: string;
  audio_text: string | null;
  retry: boolean;
  options?: string[];
  tiles?: string[];
  left?: { id: string; text: string }[];
  right?: { id: string; text: string }[];
  check?: {
    answer?: number;
    accepted?: string[];
    article?: string | null;
    target?: string[];
    pairs?: Record<string, string>;
  };
}

export type Item = IntroItem | ExerciseItem;

export interface GradeResult {
  kind: "exercise" | "intro";
  correct?: boolean;
  rating?: string;
  expected?: string;
  explanation?: string;
  note?: string;
  xp?: number;
  stage_before?: number;
  stage_after?: number;
  stage_name?: string;
  skipped?: boolean;
  message?: string;
  corrected?: string;
  better?: string;
}

export interface Summary {
  status: "completed" | "failed";
  xp: number;
  perfect: boolean;
  accuracy: number;
  answered: number;
  words: { id: number; headword: string; meaning: string; stage: number; stage_name: string }[];
  mistakes: { type: string; expected: string; headword: string | null; vocab_id: number | null }[];
  streak: { current: number; new_record: boolean; increased: boolean };
  daily_xp: number;
  daily_goal: number;
}

export interface LessonState {
  run_id: string;
  unit: string;
  lesson: number;
  status: string;
  hearts: number | null;
  progress: { done: number; total: number };
  item: Item | null;
  result?: GradeResult;
  summary?: Summary;
}

export interface Lesson {
  index: number;
  title: string;
  words: number;
  done: boolean;
  strength: number;
  state: "completed" | "current" | "locked";
}

export interface Unit {
  key: string;
  title: string;
  subtitle: string;
  icon: string;
  kind: string;
  lessons: Lesson[];
  completed: number;
  current: boolean;
}

export interface Settings {
  daily_xp_goal: number;
  hearts_enabled: boolean;
  animations: boolean;
  audio_on_flip: boolean;
  daily_target: number;
  interval_minutes: number;
  start_time: string;
  end_time: string;
  level: string;
  topics: string[];
  explanation_language: string;
  focus: string;
  paused: boolean;
  review_reminders: boolean;
  review_reminder_time: string;
  timezone: string;
}

export interface StreakInfo {
  current: number;
  studied_today: boolean;
  frozen_days: string[];
  freeze_available: boolean;
  best: number;
}

export interface Bootstrap {
  user: { first_name: string; dev: boolean };
  settings: Settings;
  topics: string[];
  xp: { today: number; goal: number };
  streak: StreakInfo;
  due: number;
  ai_available: boolean;
}

export interface Card extends Vocab {
  reason: "due" | "practice";
  stage: number;
  stage_name: string;
}

export interface WordRow extends Vocab {
  stage: number;
  stage_name: string;
  saved: boolean;
  due: string | null;
}

export interface Profile {
  xp: { today: number; goal: number; total: number };
  streak: StreakInfo;
  week: { date: string; xp: number; exercises: number }[];
  words: { encountered: number; learned: number; mastered: number; saved: number; due: number };
  accuracy: number;
  reviews: { count: number; accuracy: number };
  topics: { topic: string; answered: number; accuracy: number }[];
  stages: Record<string, number>;
  mistakes: { category: string; description: string; count: number }[];
  ai_remaining: number;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

const BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

function authHeader(): string | null {
  const data = initData();
  if (data) return `tma ${data}`;
  // Dev builds only: the server accepts this solely with MINIAPP_DEV_MODE on 127.0.0.1.
  if (import.meta.env.DEV) return "dev";
  return null;
}

export function canAuthenticate(): boolean {
  return authHeader() !== null;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const auth = authHeader();
  const headers: Record<string, string> = {};
  if (auth) headers.Authorization = auth;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(`${BASE}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      detail = (await response.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(response.status, String(detail));
  }
  return (await response.json()) as T;
}

const audioCache = new Map<string, Promise<string>>();

async function audioUrl(path: string): Promise<string> {
  const cached = audioCache.get(path);
  if (cached) return cached;
  const promise = (async () => {
    const auth = authHeader();
    const response = await fetch(`${BASE}${path}`, { headers: auth ? { Authorization: auth } : {} });
    if (!response.ok) throw new ApiError(response.status, "audio unavailable");
    return URL.createObjectURL(await response.blob());
  })();
  audioCache.set(path, promise);
  promise.catch(() => audioCache.delete(path));
  return promise;
}

export const api = {
  bootstrap: () => request<Bootstrap>("GET", "/api/bootstrap"),
  path: () => request<{ units: Unit[] }>("GET", "/api/path"),
  startLesson: (unit: string, lesson: number) => request<LessonState>("POST", "/api/lessons", { unit, lesson }),
  answer: (runId: string, itemId: string, answer: Record<string, unknown>) =>
    request<LessonState>("POST", `/api/lessons/${runId}/answer`, { item_id: itemId, answer }),
  review: () => request<{ due_count: number; cards: Card[] }>("GET", "/api/review"),
  rate: (vocabId: number, rating: string) =>
    request<{ stage: number; undo_token: string; xp: number; due: string | null }>("POST", "/api/review/rate", {
      vocab_id: vocabId,
      rating,
    }),
  undo: (token: string) => request<{ vocab_id: number }>("POST", "/api/review/undo", { token }),
  words: (q = "", saved = false) =>
    request<{ words: WordRow[] }>("GET", `/api/words?q=${encodeURIComponent(q)}&saved=${saved}`),
  toggleSave: (id: number) => request<{ saved: boolean }>("POST", `/api/words/${id}/save`),
  explain: (id: number) => request<{ text: string; source: string }>("GET", `/api/words/${id}/explain`),
  settings: () => request<Settings>("GET", "/api/settings"),
  updateSettings: (patch: Partial<Settings>) => request<Settings>("PATCH", "/api/settings", patch),
  profile: () => request<Profile>("GET", "/api/profile"),
  vocabAudio: (id: number) => audioUrl(`/api/audio/vocab/${id}`),
  exampleAudio: (id: number) => audioUrl(`/api/audio/example/${id}`),
  connectorAudio: (index: number) => audioUrl(`/api/audio/connector/${index}`),
};

export type Api = typeof api;

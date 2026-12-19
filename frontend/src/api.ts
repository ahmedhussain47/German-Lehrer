import { getTelegramInitData } from "./telegram";
import type {
  ActivityResponse,
  Category,
  ChatMessage,
  ChatResponse,
  EvaluationResponse,
  LearningMode,
  LearningProgress,
  LearnerProfile,
  ReviewRating,
} from "./types";

const SESSION_KEY = "deutsch-lehrer-mini-session";

interface StoredSession {
  accessToken: string;
  expiresAt: number;
  mode?: "telegram" | "local";
}

interface SessionResponse {
  access_token: string;
  expires_at: string;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export class AuthenticationRequiredError extends ApiError {
  constructor(message = "Open this learning space from your authorized Telegram account.") {
    super(message, 401);
    this.name = "AuthenticationRequiredError";
  }
}

export class LocalAuthenticationRequiredError extends AuthenticationRequiredError {
  constructor(readonly setupRequired: boolean) {
    super(
      setupRequired
        ? "Create a local password to access your private learning space."
        : "Sign in with your local password to continue learning.",
    );
    this.name = "LocalAuthenticationRequiredError";
  }
}

export interface LearningApi {
  initialize(): Promise<void>;
  setupLocalPassword(password: string): Promise<void>;
  loginLocal(password: string): Promise<void>;
  resetLocalPassword(oldPassword: string, newPassword: string): Promise<void>;
  isLocalSession(): boolean;
  logout(): Promise<void>;
  getProfile(): Promise<LearnerProfile>;
  getProgress(): Promise<LearningProgress>;
  getActivity(): Promise<ActivityResponse>;
  getChatHistory(): Promise<ChatMessage[]>;
  startActivity(category: Category | null, mode: LearningMode): Promise<ActivityResponse>;
  startReview(): Promise<ActivityResponse>;
  reveal(sessionId: string, revision: number): Promise<ActivityResponse>;
  answer(sessionId: string, revision: number, answer: string): Promise<
    EvaluationResponse
  >;
  rate(sessionId: string, revision: number, rating: ReviewRating): Promise<ActivityResponse>;
  sendMessage(message: string): Promise<ChatResponse>;
  setDailyGoal(goal: number | null): Promise<void>;
}

export class ApiClient implements LearningApi {
  private accessToken: string | null = null;
  private authMode: "telegram" | "local" | "bypass" | null = null;
  private initialized = false;

  async initialize(): Promise<void> {
    if (this.initialized && this.accessToken) return;

    // Check if LOCAL_AUTH_BYPASS is enabled on the backend
    // by attempting to call a protected endpoint without credentials
    try {
      const bypassCheck = await fetch("/v1/me", {
        headers: {},
      });
      if (bypassCheck.ok) {
        // Backend has LOCAL_AUTH_BYPASS enabled
        this.accessToken = "bypass-mode-no-token-required";
        this.authMode = "bypass";
        this.initialized = true;
        return;
      }
    } catch {
      // Bypass not enabled, continue with normal auth
    }

    const stored = this.readStoredSession();
    if (stored && stored.expiresAt > Date.now() + 15_000) {
      this.accessToken = stored.accessToken;
      this.authMode = stored.mode ?? (getTelegramInitData() ? "telegram" : "local");
      this.initialized = true;
      return;
    }

    this.clearStoredSession();
    const initData = getTelegramInitData();
    if (!initData) {
      const { setup_required: setupRequired } = await this.getLocalAuthStatus();
      throw new LocalAuthenticationRequiredError(setupRequired);
    }

    let response: Response;
    try {
      response = await fetch("/v1/auth/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData }),
      });
    } catch {
      throw new ApiError("The learning service is unavailable. Try again shortly.");
    }
    if (!response.ok) {
      if (response.status === 401 || response.status === 409) {
        throw new AuthenticationRequiredError(
          "Telegram verification expired. Close and reopen the Mini App, then try again.",
        );
      }
      throw new ApiError("Secure sign-in could not be completed.", response.status);
    }

    const session = (await response.json()) as SessionResponse;
    const expiresAt = Date.parse(session.expires_at);
    if (!session.access_token || !Number.isFinite(expiresAt) || expiresAt <= Date.now()) {
      throw new ApiError("The learning service returned an invalid session.");
    }
    this.accessToken = session.access_token;
    this.authMode = "telegram";
    this.initialized = true;
    this.writeStoredSession({
      accessToken: session.access_token,
      expiresAt,
      mode: "telegram",
    });
  }

  async setupLocalPassword(password: string): Promise<void> {
    await this.exchangeLocalSession("/v1/auth/local/setup", password);
  }

  async loginLocal(password: string): Promise<void> {
    await this.exchangeLocalSession("/v1/auth/local/session", password);
  }

  async resetLocalPassword(oldPassword: string, newPassword: string): Promise<void> {
    let response: Response;
    try {
      response = await fetch("/v1/auth/local/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
      });
    } catch {
      throw new ApiError("The local learning service is unavailable. Try again shortly.");
    }
    if (!response.ok) {
      const body = (await response.json().catch(() => null)) as
        | { detail?: unknown }
        | null;
      const detail = typeof body?.detail === "string" ? body.detail : null;
      throw new ApiError(
        detail ?? "Password reset could not be completed.",
        response.status,
      );
    }
    const session = (await response.json()) as SessionResponse;
    const expiresAt = Date.parse(session.expires_at);
    if (!session.access_token || !Number.isFinite(expiresAt) || expiresAt <= Date.now()) {
      throw new ApiError("The learning service returned an invalid session.");
    }
    this.accessToken = session.access_token;
    this.authMode = "local";
    this.initialized = true;
    this.writeStoredSession({
      accessToken: session.access_token,
      expiresAt,
      mode: "local",
    });
  }

  isLocalSession(): boolean {
    return this.authMode === "local";
  }

  async logout(): Promise<void> {
    if (this.accessToken) {
      try {
        const response = await fetch("/v1/auth/session", {
          method: "DELETE",
          headers: { Authorization: `Bearer ${this.accessToken}` },
        });
        if (!response.ok && response.status !== 401) {
          throw new ApiError("Sign-out could not be completed.", response.status);
        }
      } catch (error) {
        if (error instanceof ApiError) throw error;
        throw new ApiError("The learning service is unavailable. Try again shortly.");
      }
    }
    this.accessToken = null;
    this.authMode = null;
    this.initialized = false;
    this.clearStoredSession();
  }

  async getProfile(): Promise<LearnerProfile> {
    return this.request("/v1/me");
  }

  async getProgress(): Promise<LearningProgress> {
    return this.request("/v1/progress");
  }

  async getActivity(): Promise<ActivityResponse> {
    return this.request("/v1/activity");
  }

  async getChatHistory(): Promise<ChatMessage[]> {
    const response = await this.request<{ messages: ChatMessage[] }>("/v1/chat/history");
    return response.messages;
  }

  async startActivity(
    category: Category | null,
    mode: LearningMode,
  ): Promise<ActivityResponse> {
    return this.request("/v1/activity/next", {
      method: "POST",
      body: JSON.stringify({ category, mode }),
    });
  }

  async startReview(): Promise<ActivityResponse> {
    return this.request("/v1/reviews/next", { method: "POST" });
  }

  async reveal(sessionId: string, revision: number): Promise<ActivityResponse> {
    return this.request(`/v1/activity/${encodeURIComponent(sessionId)}/reveal`, {
      method: "POST",
      body: JSON.stringify({ revision }),
    });
  }

  async answer(
    sessionId: string,
    revision: number,
    answer: string,
  ): Promise<EvaluationResponse> {
    return this.request(`/v1/activity/${encodeURIComponent(sessionId)}/answer`, {
      method: "POST",
      body: JSON.stringify({ revision, answer }),
    });
  }

  async rate(
    sessionId: string,
    revision: number,
    rating: ReviewRating,
  ): Promise<ActivityResponse> {
    return this.request(`/v1/activity/${encodeURIComponent(sessionId)}/rating`, {
      method: "POST",
      body: JSON.stringify({ revision, rating }),
    });
  }

  async sendMessage(message: string): Promise<ChatResponse> {
    return this.request("/v1/chat", {
      method: "POST",
      body: JSON.stringify({ message }),
    });
  }

  async setDailyGoal(goal: number | null): Promise<void> {
    await this.request("/v1/me/daily-goal", {
      method: "PUT",
      body: JSON.stringify({ daily_goal_exercises: goal }),
    });
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    await this.initialize();
    let response: Response;
    try {
      // In bypass mode, don't send Authorization header
      const headers: Record<string, string> = {
        ...(init.body ? { "Content-Type": "application/json" } : {}),
              ...(init.headers as Record<string, string>),
      };

      // Only add Authorization header if not in bypass mode
      if (this.authMode !== "bypass" && this.accessToken) {
        headers.Authorization = `Bearer ${this.accessToken}`;
      }

      response = await fetch(path, {
        ...init,
        headers,
      });
    } catch {
      throw new ApiError("The learning service is unavailable. Check your connection.");
    }
    if (response.status === 401) {
      // Don't clear bypass mode on 401
      if (this.authMode === "bypass") {
        throw new ApiError("Authentication bypass failed. Check LOCAL_AUTH_BYPASS configuration.");
      }

      const failedMode = this.authMode;
      this.accessToken = null;
      this.authMode = null;
      this.initialized = false;
      this.clearStoredSession();
      if (failedMode === "local" || !getTelegramInitData()) {
        const { setup_required: setupRequired } = await this.getLocalAuthStatus();
        throw new LocalAuthenticationRequiredError(setupRequired);
      }
      throw new AuthenticationRequiredError(
        "Your secure session expired. Reopen the Mini App from Telegram to continue.",
      );
    }
    if (!response.ok) {
      const body = (await response.json().catch(() => null)) as
        | { detail?: unknown }
        | null;
      const detail = typeof body?.detail === "string" ? body.detail : null;
      throw new ApiError(
        detail ?? "That action could not be completed. Please try again.",
        response.status,
      );
    }
    return (await response.json()) as T;
  }

  private async getLocalAuthStatus(): Promise<{ setup_required: boolean }> {
    let response: Response;
    try {
      response = await fetch("/v1/auth/local/status");
    } catch {
      throw new ApiError("The local learning service is unavailable. Try again shortly.");
    }
    if (!response.ok) {
      throw new ApiError(
        "Local sign-in is only available from this device.",
        response.status,
      );
    }
    const body = (await response.json()) as { setup_required?: unknown };
    if (typeof body.setup_required !== "boolean") {
      throw new ApiError("The local learning service returned an invalid sign-in status.");
    }
    return { setup_required: body.setup_required };
  }

  private async exchangeLocalSession(path: string, password: string): Promise<void> {
    let response: Response;
    try {
      response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
    } catch {
      throw new ApiError("The local learning service is unavailable. Try again shortly.");
    }
    if (!response.ok) {
      const body = (await response.json().catch(() => null)) as
        | { detail?: unknown }
        | null;
      const detail = typeof body?.detail === "string" ? body.detail : null;
      if (response.status === 409 && path.endsWith("/setup")) {
        const { setup_required: setupRequired } = await this.getLocalAuthStatus();
        throw new LocalAuthenticationRequiredError(setupRequired);
      }
      throw new ApiError(
        detail ?? "Local sign-in could not be completed.",
        response.status,
      );
    }
    const session = (await response.json()) as SessionResponse;
    const expiresAt = Date.parse(session.expires_at);
    if (!session.access_token || !Number.isFinite(expiresAt) || expiresAt <= Date.now()) {
      throw new ApiError("The learning service returned an invalid session.");
    }
    this.accessToken = session.access_token;
    this.authMode = "local";
    this.initialized = true;
    this.writeStoredSession({
      accessToken: session.access_token,
      expiresAt,
      mode: "local",
    });
  }

  private readStoredSession(): StoredSession | null {
    try {
      const raw = sessionStorage.getItem(SESSION_KEY);
      if (!raw) return null;
      const stored = JSON.parse(raw) as Partial<StoredSession>;
      return typeof stored.accessToken === "string" &&
        typeof stored.expiresAt === "number"
        ? {
            accessToken: stored.accessToken,
            expiresAt: stored.expiresAt,
            mode: stored.mode === "local" ? "local" : "telegram",
          }
        : null;
    } catch (error) {
      if (error instanceof DOMException || error instanceof SyntaxError) return null;
      throw error;
    }
  }

  private writeStoredSession(session: StoredSession): void {
    try {
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
    }
  }

  private clearStoredSession(): void {
    try {
      sessionStorage.removeItem(SESSION_KEY);
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
    }
  }
}

export const learningApi = new ApiClient();

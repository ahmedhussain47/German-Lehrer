// Thin wrapper around window.Telegram.WebApp (telegram-web-app.js). Every call is
// optional so the app also runs in a normal browser (dev mode).

interface BottomButton {
  setText(text: string): void;
  show(): void;
  hide(): void;
  enable(): void;
  disable(): void;
  showProgress(leaveActive?: boolean): void;
  hideProgress(): void;
  onClick(cb: () => void): void;
  offClick(cb: () => void): void;
  isVisible: boolean;
}

interface BackButtonApi {
  show(): void;
  hide(): void;
  onClick(cb: () => void): void;
  offClick(cb: () => void): void;
}

export interface TelegramWebApp {
  initData: string;
  colorScheme?: "light" | "dark";
  version?: string;
  ready(): void;
  expand(): void;
  isVersionAtLeast?(version: string): boolean;
  disableVerticalSwipes?(): void;
  setHeaderColor?(color: string): void;
  MainButton?: BottomButton;
  BackButton?: BackButtonApi;
  HapticFeedback?: {
    impactOccurred(style: "light" | "medium" | "heavy" | "rigid" | "soft"): void;
    notificationOccurred(type: "error" | "success" | "warning"): void;
    selectionChanged(): void;
  };
  onEvent?(event: string, cb: () => void): void;
}

declare global {
  interface Window {
    Telegram?: { WebApp?: TelegramWebApp };
  }
}

export function webApp(): TelegramWebApp | undefined {
  const app = window.Telegram?.WebApp;
  return app && app.initData ? app : undefined;
}

export function initTelegram(): void {
  const app = window.Telegram?.WebApp;
  if (!app) return;
  app.ready();
  app.expand();
  // vertical swipes would close the app while dragging flashcards
  if (app.isVersionAtLeast?.("7.7")) app.disableVerticalSwipes?.();
  const sync = () => document.documentElement.setAttribute("data-scheme", app.colorScheme ?? "light");
  sync();
  app.onEvent?.("themeChanged", sync);
}

export function initData(): string {
  return window.Telegram?.WebApp?.initData ?? "";
}

export type HapticKind = "success" | "error" | "warning" | "light" | "medium" | "heavy" | "select";

export function haptic(kind: HapticKind): void {
  const feedback = window.Telegram?.WebApp?.HapticFeedback;
  if (!feedback) {
    if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") {
      navigator.vibrate(kind === "error" ? [20, 40, 20] : 10);
    }
    return;
  }
  if (kind === "success" || kind === "error" || kind === "warning") feedback.notificationOccurred(kind);
  else if (kind === "select") feedback.selectionChanged();
  else feedback.impactOccurred(kind);
}

export function mainButton(): BottomButton | undefined {
  return webApp()?.MainButton;
}

export function backButton(): BackButtonApi | undefined {
  return webApp()?.BackButton;
}

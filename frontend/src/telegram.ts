export interface TelegramWebApp {
  initData: string;
  ready(): void;
  expand(): void;
  HapticFeedback?: {
    impactOccurred(style: "light" | "medium" | "heavy" | "rigid" | "soft"): void;
    notificationOccurred(type: "error" | "success" | "warning"): void;
  };
}

declare global {
  interface Window {
    Telegram?: {
      WebApp?: TelegramWebApp;
    };
  }
}

export function initializeTelegram(): void {
  const webApp = window.Telegram?.WebApp;
  webApp?.ready();
  webApp?.expand();
}

export function getTelegramInitData(): string {
  return window.Telegram?.WebApp?.initData ?? "";
}

export function haptic(
  type: "light" | "medium" | "heavy" | "success" | "error",
): void {
  const feedback = window.Telegram?.WebApp?.HapticFeedback;
  if (type === "success" || type === "error") {
    feedback?.notificationOccurred(type);
    return;
  }
  if (feedback) {
    feedback.impactOccurred(type);
  } else if (typeof navigator.vibrate === "function") {
    navigator.vibrate(type === "heavy" ? 30 : 12);
  }
}

import { motion, useReducedMotion } from "motion/react";
import { createContext, useContext, useEffect, useRef, type ReactNode } from "react";
import { api as realApi, type Api } from "./api";
import { backButton, mainButton } from "./telegram";

export interface Prefs {
  animations: boolean;
  audioOnFlip: boolean;
}

export const PrefsContext = createContext<Prefs>({ animations: true, audioOnFlip: true });
export const ApiContext = createContext<Api>(realApi);

export function useApi(): Api {
  return useContext(ApiContext);
}

/** Animations run only if the setting is on and the OS does not ask for reduced motion. */
export function useAnimations(): boolean {
  const prefs = useContext(PrefsContext);
  const reduced = useReducedMotion();
  return prefs.animations && !reduced;
}

export function usePrefs(): Prefs {
  return useContext(PrefsContext);
}

export function playUrl(url: Promise<string>): void {
  url
    .then((src) => {
      const audio = new Audio(src);
      return audio.play();
    })
    .catch(() => undefined);
}

interface MainButtonOptions {
  text: string;
  visible: boolean;
  enabled: boolean;
  progress?: boolean;
  onClick: () => void;
  tone?: "primary" | "success" | "danger";
}

/** Telegram's native MainButton when available, otherwise an in-page button. */
export function ActionBar(opts: MainButtonOptions) {
  const btn = mainButton();
  const handler = useRef(opts.onClick);
  handler.current = opts.onClick;

  useEffect(() => {
    if (!btn) return;
    const cb = () => handler.current();
    btn.onClick(cb);
    return () => {
      btn.offClick(cb);
      btn.hide();
    };
  }, [btn]);

  useEffect(() => {
    if (!btn) return;
    btn.setText(opts.text);
    if (opts.visible) btn.show();
    else btn.hide();
    if (opts.enabled) btn.enable();
    else btn.disable();
    if (opts.progress) btn.showProgress(true);
    else btn.hideProgress();
  }, [btn, opts.text, opts.visible, opts.enabled, opts.progress]);

  if (btn || !opts.visible) return null;
  return (
    <div className="action-bar">
      <button
        type="button"
        className={`btn btn-${opts.tone ?? "primary"} btn-block`}
        disabled={!opts.enabled || opts.progress}
        onClick={opts.onClick}
      >
        {opts.progress ? "…" : opts.text}
      </button>
    </div>
  );
}

/** Telegram's BackButton while ``onBack`` is set; returns whether it is native. */
export function useBackButton(onBack: (() => void) | null): boolean {
  const btn = backButton();
  const handler = useRef(onBack);
  handler.current = onBack;
  useEffect(() => {
    if (!btn) return;
    if (!onBack) {
      btn.hide();
      return;
    }
    const cb = () => handler.current?.();
    btn.onClick(cb);
    btn.show();
    return () => {
      btn.offClick(cb);
      btn.hide();
    };
  }, [btn, onBack]);
  return Boolean(btn);
}

export function ProgressBar({ value, label }: { value: number; label?: string }) {
  const animate = useAnimations();
  const clamped = Math.max(0, Math.min(1, value));
  return (
    <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={Math.round(clamped * 100)} aria-label={label}>
      <motion.div
        className="progress-fill"
        initial={false}
        animate={{ scaleX: clamped }}
        transition={animate ? { type: "spring", stiffness: 140, damping: 22 } : { duration: 0 }}
      />
    </div>
  );
}

export function Screen({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <div className={`screen ${className}`}>{children}</div>;
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error-box" role="alert">
      <p>{message}</p>
      {onRetry && (
        <button type="button" className="btn btn-ghost" onClick={onRetry}>
          Nochmal versuchen
        </button>
      )}
    </div>
  );
}

export function Spinner() {
  return <div className="spinner" aria-label="Lädt" />;
}

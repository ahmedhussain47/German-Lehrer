import { motion, type TargetAndTransition } from "motion/react";
import type { ReactNode } from "react";
import type { ExerciseItem } from "../../lib/api";
import { useAnimations } from "../../lib/ui";

export type Answer = Record<string, unknown>;

export interface ExerciseProps {
  item: ExerciseItem;
  /** after "Check": inputs are frozen and the verdict is shown */
  locked: boolean;
  verdict: boolean | null;
  onAnswer: (answer: Answer | null) => void;
  onSubmit?: () => void;
}

const POP: TargetAndTransition = { scale: [1, 1.07, 1], transition: { duration: 0.28 } };
const SHAKE: TargetAndTransition = { x: [0, -9, 9, -6, 6, -2, 0], transition: { duration: 0.38 } };

/** A wrapper that pops (correct) or shakes (wrong) once when ``feedback`` is set. */
export function Feedbacking({
  feedback,
  children,
  className,
  as = "div",
  ...rest
}: {
  feedback: "pop" | "shake" | null;
  children: ReactNode;
  className?: string;
  as?: "div" | "button";
} & Record<string, unknown>) {
  const animate = useAnimations();
  const Tag = as === "button" ? motion.button : motion.div;
  const target = !animate || !feedback ? undefined : feedback === "pop" ? POP : SHAKE;
  return (
    <Tag className={className} animate={target} {...rest}>
      {children}
    </Tag>
  );
}

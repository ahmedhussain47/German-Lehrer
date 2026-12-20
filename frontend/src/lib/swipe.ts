export type FsrsRating = "again" | "hard" | "good" | "easy";

export const SWIPE_THRESHOLD = 110;

/** The rating a drag offset would give: left = Again, right = Good, up = Easy. */
export function swipeRating(dx: number, dy: number, threshold = SWIPE_THRESHOLD): FsrsRating | null {
  if (-dy > threshold && -dy > Math.abs(dx)) return "easy";
  if (dx > threshold) return "good";
  if (dx < -threshold) return "again";
  return null;
}

/** Where a released card flies to (off screen in the swipe direction). */
export function flingTarget(rating: FsrsRating, width = 420, height = 760): { x: number; y: number } {
  switch (rating) {
    case "easy":
      return { x: 0, y: -height };
    case "good":
      return { x: width * 1.3, y: 40 };
    case "hard":
      return { x: 0, y: height };
    default:
      return { x: -width * 1.3, y: 40 };
  }
}

export const RATING_LABEL: Record<FsrsRating, string> = {
  again: "Nochmal",
  hard: "Schwer",
  good: "Gut",
  easy: "Leicht",
};

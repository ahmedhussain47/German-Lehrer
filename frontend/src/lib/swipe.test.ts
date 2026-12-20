import { describe, expect, it } from "vitest";
import { flingTarget, SWIPE_THRESHOLD, swipeRating } from "./swipe";

describe("swipe direction to FSRS rating", () => {
  it("left is Again, right is Good, up is Easy", () => {
    expect(swipeRating(-200, 0)).toBe("again");
    expect(swipeRating(200, 10)).toBe("good");
    expect(swipeRating(20, -200)).toBe("easy");
  });
  it("needs the threshold (otherwise the card springs back)", () => {
    expect(swipeRating(SWIPE_THRESHOLD - 1, 0)).toBeNull();
    expect(swipeRating(-(SWIPE_THRESHOLD - 1), 0)).toBeNull();
    expect(swipeRating(0, -(SWIPE_THRESHOLD - 1))).toBeNull();
    expect(swipeRating(SWIPE_THRESHOLD + 1, 0)).toBe("good");
  });
  it("down never rates, diagonal up goes to the stronger axis", () => {
    expect(swipeRating(0, 300)).toBeNull();
    expect(swipeRating(250, -150)).toBe("good");
    expect(swipeRating(-150, -250)).toBe("easy");
  });
  it("flings off screen in the swipe direction", () => {
    expect(flingTarget("again").x).toBeLessThan(-400);
    expect(flingTarget("good").x).toBeGreaterThan(400);
    expect(flingTarget("easy").y).toBeLessThan(-400);
  });
});

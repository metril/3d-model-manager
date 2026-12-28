import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { PlaybackBar } from "./PlaybackBar";
import { action, guide } from "./fixtures.test-util";
import { flattenGuide } from "./guideMath";
import { createGuidePlayback } from "./playback";

const actions = flattenGuide(guide([action("a"), action("b")], [action("c")]));
const button = (name: string) => screen.getByRole("button", { name });

it("steps, scrubs and counts within the step", () => {
  const playback = createGuidePlayback(() => false);
  render(<PlaybackBar playback={playback} actions={actions} />);
  expect(screen.queryByTestId("playback-bar")).toBeNull();

  act(() => playback.show("a"));
  expect(screen.getByText("Action 1 of 2")).toBeTruthy();
  expect(button("Previous action").hasAttribute("disabled")).toBe(true);
  fireEvent.click(button("Pause"));
  expect(playback.getSnapshot().playing).toBe(false);
  fireEvent.click(button("Next action"));
  expect(screen.getByText("Action 2 of 2")).toBeTruthy();

  const slider = screen.getByRole("slider");
  act(() => playback.seek(0.5));
  expect(slider.getAttribute("aria-valuenow")).toBe("1.50");
  fireEvent.keyDown(slider, { key: "ArrowRight" });
  expect(playback.getProgress()).toBeCloseTo(0.6);

  fireEvent.click(button("Next action"));
  expect(screen.getByText("Action 1 of 1")).toBeTruthy();
  expect(button("Next action").hasAttribute("disabled")).toBe(true);
  fireEvent.click(button("Leave the guide"));
  expect(screen.queryByTestId("playback-bar")).toBeNull();
});

it("offers Retry when a newer version of a loaded action can't be read", () => {
  const playback = createGuidePlayback(() => false);
  render(<PlaybackBar playback={playback} actions={actions} />);
  let retried = 0;
  act(() => {
    playback.show("a");
    playback.setRetry(() => retried++);
  });
  fireEvent.click(button("Retry"));
  expect(retried).toBe(1);
});

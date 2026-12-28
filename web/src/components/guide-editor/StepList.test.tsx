import { fireEvent, render, screen } from "@testing-library/react";
import { useReducer } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { EditorContext, type EditorValue } from "./context";
import { EMPTY_DRAFT, addSection, addStep, emptyStep, historyReducer, newHistory, viewOf } from "./draft";
import { StepList } from "./StepList";

afterEach(() => vi.restoreAllMocks());

const start = [
  ["a", ["1", "2"]],
  ["b", ["3", "4"]],
].reduce((draft, [section, steps]) => {
  const next = addSection(draft, section as string, section as string);
  return (steps as string[]).reduce((d, id) => addStep(d, section as string, emptyStep(id, `Step ${id}`)), next);
}, EMPTY_DRAFT);

const drawn = vi.fn<(order: string[][]) => void>();
const order = () => drawn.mock.lastCall![0];
function Harness() {
  const [history, dispatch] = useReducer(historyReducer, start, newHistory);
  const draft = history.present;
  drawn(draft.sections.map((s) => s.steps));
  const value = { draft, view: viewOf(draft, new Map()), edit: (change) => dispatch({ type: "edit", change }) } as EditorValue;
  return (
    <EditorContext.Provider value={value}>
      <StepList stepId={null} warned={new Set()} onSelect={() => {}} />
    </EditorContext.Provider>
  );
}

/** A heading of 24px, then rows of 36px, down the page. */
function layout() {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    let top = 0;
    let box = { top: 0, height: 0 };
    for (const section of document.querySelectorAll("section")) {
      const rows = section.querySelectorAll("li");
      if (this === section.firstElementChild) box = { top, height: 24 };
      const height = 24 + rows.length * 36;
      if (this === section) box = { top, height };
      rows.forEach((row, i) => {
        if (this === row) box = { top: top + 24 + i * 36, height: 36 };
      });
      top += height;
    }
    return { ...box, left: 0, x: 0, y: box.top, width: 200, right: 200, bottom: box.top + box.height, toJSON: () => "" };
  });
}

const tick = () => new Promise((r) => setTimeout(r, 20));

async function press(step: string, key: "ArrowDown" | "ArrowUp", times = 1) {
  const grip = screen.getByRole("button", { name: `Reorder Step ${step}` });
  grip.focus();
  fireEvent.keyDown(grip, { code: "Space", key: " " });
  await tick();
  for (let i = 0; i < times; i++) {
    fireEvent.keyDown(grip, { code: key, key });
    await tick();
  }
  fireEvent.keyDown(grip, { code: "Space", key: " " });
  await tick();
}

it("moves one place per arrow, across sections too", async () => {
  layout();
  render(<Harness />);
  await press("2", "ArrowDown");
  expect(order()).toEqual([["1"], ["2", "3", "4"]]);
  await press("2", "ArrowDown");
  expect(order()).toEqual([["1"], ["3", "2", "4"]]);
  await press("3", "ArrowUp");
  expect(order()).toEqual([["1", "3"], ["2", "4"]]);
  // And on past the first step of the section above, by its heading.
  await press("2", "ArrowUp", 3);
  expect(order()).toEqual([["2", "1", "3"], ["4"]]);
});

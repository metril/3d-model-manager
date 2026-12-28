import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { useGuideOutline } from "@/api/guides";
import type { ModelDetail } from "@/api/types";
import { GuideCard } from "./GuideCard";

vi.mock("@/api/guides", () => ({ useGuideOutline: vi.fn() }));

const model = { current_revision: { id: 1 } } as ModelDetail;
function show(query: object) {
  vi.mocked(useGuideOutline).mockReturnValue(query as ReturnType<typeof useGuideOutline>);
  return render(
    <GuideCard model={model} title="Guide">
      {() => <p>steps</p>}
    </GuideCard>,
  );
}

it("keeps an open guide when a later read fails", () => {
  show({ data: {}, isError: true, isLoading: false });
  expect(screen.getByText("steps")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});

it("offers to retry when nothing could be read", () => {
  const refetch = vi.fn();
  show({ data: undefined, isError: true, isLoading: false, refetch });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(refetch).toHaveBeenCalled();
});

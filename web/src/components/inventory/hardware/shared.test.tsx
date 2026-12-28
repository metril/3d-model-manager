import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import "@/i18n";
import { LoadMore } from "./shared";

describe("LoadMore", () => {
  it("keeps its button, and so the focus on it, while it loads", () => {
    const more = (loading: boolean) => <LoadMore more loading={loading} failed={false} onMore={() => {}} />;
    const view = render(more(false));
    const button = screen.getByRole("button", { name: "Load more" });
    button.focus();
    view.rerender(more(true));
    view.rerender(more(false));
    expect(screen.getByRole("button", { name: "Load more" })).toBe(button);
    expect(document.activeElement).toBe(button);
  });
});

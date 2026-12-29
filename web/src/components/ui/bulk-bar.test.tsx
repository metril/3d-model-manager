import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { BulkBar } from "./bulk-bar";
import { Button } from "./button";

describe("BulkBar", () => {
  it("fills its outlined buttons so they read on the tint", () => {
    render(
      <BulkBar count={2} countLabel="2 selected" clearLabel="Clear" onClear={vi.fn()}>
        <Button variant="outline">Move</Button>
      </BulkBar>,
    );
    const bar = screen.getByRole("toolbar", { name: "2 selected" });
    expect(bar.className).toContain("[&_[data-variant=outline]]:bg-card");
    expect(bar.className).toContain("[&_[data-variant=outline]]:border-foreground/55");
    expect(screen.getByRole("button", { name: "Move" })).toHaveAttribute("data-variant", "outline");
  });
});

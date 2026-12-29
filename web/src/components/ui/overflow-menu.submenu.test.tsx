import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { OverflowMenu } from "@/components/ui/overflow-menu";

it("opens a submenu's items beside the menu", async () => {
  render(
    <OverflowMenu
      ariaLabel="More"
      groups={[{ items: [{ id: "layout", label: "Layout", submenu: <DropdownMenuItem>Reset layout</DropdownMenuItem> }] }]}
    />,
  );
  fireEvent.keyDown(screen.getByRole("button", { name: "More" }), { key: "Enter" });
  fireEvent.keyDown(screen.getByRole("menuitem", { name: "Layout" }), { key: "ArrowRight" });
  expect(await screen.findByRole("menuitem", { name: "Reset layout" })).toBeInTheDocument();
});

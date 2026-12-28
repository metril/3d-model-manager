import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { expect, test } from "vitest";

import "@/i18n";
import { Button } from "./button";
import { DialogTitle } from "./dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "./dropdown-menu";
import { FormDialog } from "./form-dialog";

function Page() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Plain</Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button>Menu</Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem onSelect={() => setOpen(true)}>Edit</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <FormDialog open={open} onOpenChange={setOpen} dirty={false}>
        <DialogTitle>Form</DialogTitle>
        <input autoFocus aria-label="Field" />
      </FormDialog>
      <FormDialog open={false} onOpenChange={() => {}} dirty={false}>
        <DialogTitle>Other</DialogTitle>
      </FormDialog>
    </>
  );
}

async function closeAndExpect(opener: HTMLElement) {
  await screen.findByRole("dialog");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  await waitFor(() => expect(opener).toHaveFocus());
}

test("closing gives the focus back to the button that opened it", async () => {
  render(<Page />);
  const button = screen.getByRole("button", { name: "Plain" });
  button.focus();
  fireEvent.click(button);
  await closeAndExpect(button);
});

test("closing gives the focus back to the button of the menu that opened it", async () => {
  render(<Page />);
  const button = screen.getByRole("button", { name: "Menu" });
  button.focus();
  fireEvent.keyDown(button, { key: "Enter" });
  const item = await screen.findByRole("menuitem", { name: "Edit" });
  item.focus();
  fireEvent.click(item);
  await closeAndExpect(button);
});

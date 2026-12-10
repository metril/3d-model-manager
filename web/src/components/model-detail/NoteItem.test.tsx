import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { NoteItem } from "@/components/model-detail/NoteItem";
import type { NoteOut } from "@/api/types";

const NOTE: NoteOut = {
  id: 1,
  model_id: 1,
  revision_id: null,
  body: "Printed at 0.2mm without issue.",
  created_at: "2026-06-01T12:00:00Z",
  updated_at: "2026-06-01T12:00:00Z",
};

function renderNote(onDelete = vi.fn(), onSave = vi.fn()) {
  return {
    onDelete,
    onSave,
    ...render(
      <ul>
        <NoteItem note={NOTE} isSaving={false} onSave={onSave} onDelete={onDelete} />
      </ul>,
    ),
  };
}

describe("NoteItem", () => {
  it("hides the note at once but only deletes after the undo window", () => {
    vi.useFakeTimers();
    try {
      const { onDelete } = renderNote();

      fireEvent.click(screen.getByRole("button", { name: "Delete" }));

      expect(screen.queryByText("Printed at 0.2mm without issue.")).not.toBeInTheDocument();
      expect(onDelete).not.toHaveBeenCalled();
      act(() => {
        vi.advanceTimersByTime(6000);
      });
      expect(onDelete).toHaveBeenCalledOnce();
    } finally {
      vi.useRealTimers();
    }
  });

  it("flushes a pending delete on unmount instead of dropping it", () => {
    const { onDelete, unmount } = renderNote();

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDelete).not.toHaveBeenCalled();
    unmount();

    expect(onDelete).toHaveBeenCalledOnce();
  });

  it("still enters the inline edit form via Edit, unaffected by the delete gate", () => {
    renderNote();

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));

    expect(screen.getByDisplayValue(NOTE.body)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
  });
});

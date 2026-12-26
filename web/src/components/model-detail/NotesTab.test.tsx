import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelDetail } from "@/api/types";
import { NotesTab } from "@/components/model-detail/NotesTab";

const { me } = vi.hoisted(() => ({ me: { current: { id: 1, role: "user", permissions: [] as string[] } } }));

vi.mock("@/api/auth", () => ({ useAuth: () => ({ can: () => true, data: me.current }) }));
vi.mock("@/api/library", () => {
  const mutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false });
  return { useCreateNote: mutation, usePatchNote: mutation, useDeleteNote: mutation };
});
const model = (author: number) =>
  ({
    id: 1,
    slug: "m",
    notes: [
      { id: 1, model_id: 1, revision_id: null, body: "n", created_by_user_id: author, created_at: "2026-06-01T12:00:00Z", updated_at: "2026-06-01T12:00:00Z" },
    ],
  }) as unknown as ModelDetail;

describe("NotesTab", () => {
  it.each([
    ["the author", "user", 1, true],
    ["an admin", "admin", 2, true],
    ["another user", "user", 2, false],
  ])("Edit and Delete for %s", (_who, role, author, shown) => {
    me.current = { id: 1, role, permissions: [] };
    render(<NotesTab model={model(author)} />);
    expect(screen.queryByRole("button", { name: "Edit" }) != null).toBe(shown);
    expect(screen.queryByRole("button", { name: "Delete" }) != null).toBe(shown);
  });
});

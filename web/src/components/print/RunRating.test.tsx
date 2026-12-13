import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Me } from "@/api/auth";
import { arch } from "@/components/print/archiveTestUtils";
import { RunRating } from "@/components/print/RunRating";

const m = vi.hoisted(() => ({ post: vi.fn(), patch: vi.fn(), success: vi.fn(), error: vi.fn(), me: { current: undefined as unknown } }));
vi.mock("@/api/client", async (orig) => ({
  ...(await orig<typeof import("@/api/client")>()),
  api: { post: m.post, patch: m.patch },
}));
vi.mock("sonner", () => ({ toast: { success: m.success, error: m.error } }));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ data: m.me.current }) }));

const owner = { id: 1, role: "member", permissions: [], printer_access: {} } as unknown as Me;
const stranger = { id: 2, role: "member", permissions: [], printer_access: {} } as unknown as Me;

function view(a = arch()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <RunRating archive={a} />
    </QueryClientProvider>,
  );
}
const open = () => fireEvent.pointerDown(screen.getByRole("button", { name: /^Rating:/ }), { button: 0 });
const undo = () => (m.success.mock.calls.at(-1)![1] as { action: { onClick: () => void } }).action.onClick();

beforeEach(() => {
  Object.values(m).forEach((f) => "mockReset" in f && f.mockReset());
  m.post.mockResolvedValue({});
  m.patch.mockResolvedValue({});
  m.me.current = owner;
});

describe("RunRating", () => {
  it("rates Bad and offers Undo back to unrated", async () => {
    view();
    fireEvent.click(screen.getByRole("button", { name: "Bad" }));
    await waitFor(() => expect(m.post).toHaveBeenCalledWith("/archives/1/verdict", { verdict: "bad", source: "card" }));
    await waitFor(() => expect(m.success).toHaveBeenCalledWith("Marked bad. Counts as a failed print.", expect.anything()));
    undo();
    await waitFor(() => expect(m.post).toHaveBeenLastCalledWith("/archives/1/verdict", { verdict: null, source: "card" }));
  });

  it("undoing Bad restores the manual result override it replaced", async () => {
    view(arch({ result_override: "completed", user_verdict: null }));
    fireEvent.click(screen.getByRole("button", { name: "Bad" }));
    await waitFor(() => expect(m.success).toHaveBeenCalled());
    undo();
    await waitFor(() => expect(m.patch).toHaveBeenCalledWith("/archives/1", { result_override: "completed" }));
  });

  it("undoing a change back from Bad restores the failure reason", async () => {
    view(arch({ user_verdict: "bad", result_override: "failed", run: { failure_reason: "spaghetti" } as never }));
    open();
    fireEvent.click(await screen.findByRole("menuitem", { name: /Good/ }));
    await waitFor(() => expect(m.success).toHaveBeenCalledWith("Marked good.", expect.anything()));
    undo();
    await waitFor(() =>
      expect(m.post).toHaveBeenLastCalledWith("/archives/1/verdict", { verdict: "bad", source: "card", failure_reason: "spaghetti" }),
    );
    expect(m.patch).not.toHaveBeenCalled();
  });

  it("shows a chip when rated and clears from its menu", async () => {
    view(arch({ user_verdict: "good" }));
    expect(screen.queryByRole("button", { name: "Bad" })).toBeNull();
    open();
    fireEvent.click(await screen.findByRole("menuitem", { name: "Clear rating" }));
    await waitFor(() => expect(m.post).toHaveBeenCalledWith("/archives/1/verdict", { verdict: null, source: "card" }));
    await waitFor(() => expect(m.success).toHaveBeenCalledWith("Rating cleared.", expect.anything()));
  });

  it("toasts when saving fails", async () => {
    m.post.mockRejectedValue(new Error("nope"));
    view();
    fireEvent.click(screen.getByRole("button", { name: "Good" }));
    await waitFor(() => expect(m.error).toHaveBeenCalledWith("Couldn't save the rating"));
    expect(m.success).not.toHaveBeenCalled();
  });

  it("shows people who cannot rate a plain label, or nothing", () => {
    m.me.current = stranger;
    const { unmount } = view(arch({ user_verdict: "bad" }));
    expect(screen.getByText("Bad")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
    unmount();
    view();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

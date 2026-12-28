import type { ReactNode } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectDetailPage } from "@/pages/ProjectDetailPage";

const { auth, idle, toastInfo, runs } = vi.hoisted(() => ({
  auth: { id: 7 },
  toastInfo: vi.fn(),
  runs: { data: [] as unknown[] },
  idle: () => ({ mutate: () => {}, isPending: false }),
}));

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
  useNavigate: () => vi.fn(),
  useParams: () => ({ id: "1" }),
}));
vi.mock("@/api/auth", () => ({ useAuth: () => ({ data: auth, can: (perm: string) => perm !== "admin" }) }));
vi.mock("@/api/archives", () => ({ useArchives: () => runs }));
vi.mock("sonner", () => ({ toast: { info: toastInfo, success: vi.fn(), error: vi.fn() } }));
vi.mock("@/api/library", () => ({ useModelSearchQuery: () => ({ data: undefined }) }));
vi.mock("@/components/tags/EntityTags", () => ({ EntityTags: () => null }));
vi.mock("@/api/projects", async (orig) => ({
  ...(await orig<typeof import("@/api/projects")>()),
  useProject: () => ({
    isLoading: false,
    data: {
      id: 1,
      name: "Robot",
      status: "active",
      is_template: false,
      created_by_user_id: 7,
      notes: "",
      items: [],
      attachments: [],
      tag_refs: [],
      progress: { percent: 0, parts_done: 0, parts_total: 0, purchased_total: 0, purchased_acquired: 0 },
      cost: { filament_g: 0, print_time_s: 0, print_cost: 0, purchased_cost: 0, total_cost: 0, estimated_remaining_cost: 0, complete: true, unpriced: [] },
    },
  }),
  useProjectArchives: () => ({ data: [] }),
  useProjectTimeline: () => ({ data: [] }),
  usePatchProject: idle,
  useDeleteProject: idle,
  useQueueRemaining: idle,
  useCreateTemplate: idle,
  useAddItem: idle,
  usePatchItem: idle,
  useDeleteItem: idle,
  useLinkArchives: () => ({
    isPending: false,
    mutate: (_: unknown, opts?: { onSuccess?: (res: { skipped: number[] }) => void }) => opts?.onSuccess?.({ skipped: [5] }),
  }),
  useUploadAttachment: idle,
  useDeleteAttachment: idle,
}));

describe("ProjectDetailPage permissions", () => {
  beforeEach(() => {
    auth.id = 7;
  });

  it("lets the creator edit and delete", () => {
    render(<ProjectDetailPage />);
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument();
    expect(screen.getByLabelText("Status")).toBeEnabled();
  });

  it("hides editing from another member but keeps save as template", () => {
    auth.id = 8;
    render(<ProjectDetailPage />);
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /queue remaining/i })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Status")).toBeDisabled();
    expect(screen.getByRole("button", { name: /template/i })).toBeInTheDocument();
  });
});

describe("ProjectDetailPage run links", () => {
  it("says when someone else's run was skipped", () => {
    auth.id = 7;
    runs.data = [{ id: 5, result: "completed", model_name: "Vase" }];
    render(<ProjectDetailPage />);
    fireEvent.change(screen.getByLabelText("Archive to link"), { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: "Link" }));
    expect(toastInfo).toHaveBeenCalledWith("Skipped 1 that belongs to someone else.");
    runs.data = [];
  });
});

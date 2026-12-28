import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";

import { ApiKeysCard } from "@/components/settings/ApiKeysCard";

const { getMock, postMock, deleteMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  deleteMock: vi.fn(),
}));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock, delete: deleteMock } };
});

vi.mock("@/api/auth", () => ({ useAuth: () => ({ data: { id: 1 } }) }));

const writeText = vi.fn().mockResolvedValue(undefined);

let client: QueryClient;

function renderCard() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client = queryClient;
  return render(
    <QueryClientProvider client={queryClient}>
      <ApiKeysCard />
    </QueryClientProvider>,
  );
}

const KEY = {
  id: 1,
  label: "Home Assistant",
  key_prefix: "tdmm_abcde",
  scopes: ["read", "control"],
  printer_ids: null,
  expires_at: null,
  rate_limit_per_min: 120,
  created_at: "2026-10-01T00:00:00Z",
  last_used_at: null,
  user_id: 1,
  username: "admin",
};

describe("ApiKeysCard", () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
    deleteMock.mockReset();
    writeText.mockClear();
    Object.assign(navigator, { clipboard: { writeText } });
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path === "/printers" ? [{ id: 7, name: "A1 mini" }] : [KEY]),
    );
  });

  it("lists keys with scopes and never a secret", async () => {
    renderCard();
    expect(await screen.findByText("Home Assistant")).toBeInTheDocument();
    const scopes = screen.getByRole("list", { name: "Home Assistant scopes" });
    expect(scopes).toHaveTextContent("Printer statusread");
    expect(scopes).toHaveTextContent("Printer controlcontrol");
    expect(screen.getByText(/tdmm_abcde/)).toBeInTheDocument();
  });

  it("creates a key in a dialog, shows the secret once, and Done closes it", async () => {
    postMock.mockResolvedValue({ ...KEY, id: 2, label: "CI", key: "tdmm_SECRETVALUE" });
    renderCard();
    await screen.findByText("Home Assistant");
    expect(screen.queryByLabelText("Key label")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Create key" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Key label"), { target: { value: "CI" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "Queue" }));
    fireEvent.click(await within(dialog).findByRole("button", { name: "Printers: On all printers" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: "A1 mini" }));
    expect(screen.getByRole("checkbox", { name: "All printers" })).not.toBeChecked();
    fireEvent.keyDown(screen.getByRole("checkbox", { name: "A1 mini" }), { key: "Escape" });
    expect(within(dialog).getByRole("button", { name: "Printers: Only on A1 mini" })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Expires"), { target: { value: "30" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][0]).toBe("/settings/api-keys");
    expect(postMock.mock.calls[0][1]).toMatchObject({
      label: "CI",
      scopes: ["read", "queue"],
      printer_ids: [7],
      expires_in_days: 30,
    });
    expect(await screen.findByLabelText("New API key")).toHaveTextContent("tdmm_SECRETVALUE");
    // The secret is shown once: Escape must not discard it.
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(await screen.findByLabelText("New API key")).toHaveTextContent("tdmm_SECRETVALUE");
    fireEvent.click(screen.getByRole("button", { name: /Done/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByText("tdmm_SECRETVALUE")).not.toBeInTheDocument();
  });

  async function openCreate() {
    renderCard();
    await screen.findByText("Home Assistant");
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));
    const dialog = await screen.findByRole("dialog");
    const box = (name: string) => within(dialog).getByRole("checkbox", { name });
    return { dialog, box };
  }

  it("offers every scope in any mix, with areas taking Models along", async () => {
    postMock.mockResolvedValue({ ...KEY, key: "tdmm_MIX" });
    const { dialog, box } = await openCreate();
    expect(within(dialog).getByRole("checkbox", { checked: true })).toBe(box("Printer status"));
    fireEvent.click(box("Slicing"));
    expect(box("Models")).toBeChecked();
    // Unticking Models takes its areas with it.
    fireEvent.click(box("Models"));
    expect(box("Slicing")).not.toBeChecked();
    for (const name of ["File changes", "Printer control", "Queue", "Uploads"]) fireEvent.click(box(name));
    fireEvent.change(within(dialog).getByLabelText("Key label"), { target: { value: "AI" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const sent = postMock.mock.calls[0][1].scopes as string[];
    expect([...sent].sort()).toEqual(["control", "files", "library", "queue", "read", "upload"]);
  });

  it("says live what the key can do to printers", async () => {
    const { dialog, box } = await openCreate();
    const says = (text: string) => expect(within(dialog).getByRole("status")).toHaveTextContent(text);
    says("Can't control printers or print.");
    fireEvent.click(box("Queue"));
    says("Can start prints.");
    fireEvent.click(box("Printer control"));
    says("Can control printers and start prints.");
    fireEvent.click(box("Queue"));
    says("Can control printers.");
  });

  it("drops the printer limit while no printer scope is ticked", async () => {
    postMock.mockResolvedValue({ ...KEY, key: "tdmm_NOLIMIT" });
    const { dialog, box } = await openCreate();
    fireEvent.click(await within(dialog).findByRole("button", { name: "Printers: On all printers" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: "A1 mini" }));
    fireEvent.keyDown(screen.getByRole("checkbox", { name: "A1 mini" }), { key: "Escape" });
    fireEvent.click(box("Printer status"));
    // Hidden by CSS, which keeps its room.
    expect(within(dialog).getByRole("button", { name: /^Printers:/ })).toHaveClass("invisible");
    fireEvent.click(box("Models"));
    fireEvent.change(within(dialog).getByLabelText("Key label"), { target: { value: "lib" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toMatchObject({ scopes: ["library"], printer_ids: null });
  });

  it("brings the earlier printers back, and never sends one that has gone", async () => {
    postMock.mockResolvedValue({ ...KEY, key: "tdmm_BACK" });
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path === "/printers" ? [{ id: 7, name: "A1 mini" }, { id: 8, name: "X1C" }] : [KEY]),
    );
    const { dialog, box } = await openCreate();
    fireEvent.click(await within(dialog).findByRole("button", { name: "Printers: On all printers" }));
    for (const name of ["A1 mini", "X1C"]) fireEvent.click(await screen.findByRole("checkbox", { name }));
    fireEvent.keyDown(screen.getByRole("checkbox", { name: "X1C" }), { key: "Escape" });
    fireEvent.click(box("Printer status"));
    fireEvent.click(box("Printer status"));
    expect(within(dialog).getByRole("button", { name: "Printers: Only on 2 printers" })).not.toHaveClass("invisible");
    act(() => {
      client.setQueryData(["printers"], [{ id: 8, name: "X1C" }]);
    });
    expect(await within(dialog).findByRole("button", { name: "Printers: Only on X1C" })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Key label"), { target: { value: "p" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toMatchObject({ printer_ids: [8] });
  });

  it("shows the server's refusal", async () => {
    postMock.mockRejectedValue(new ApiError(403, "you lack the permission"));
    const { dialog } = await openCreate();
    fireEvent.change(within(dialog).getByLabelText("Key label"), { target: { value: "x" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("you lack the permission");
  });

  it("rotates a key after confirming and shows the new secret", async () => {
    postMock.mockResolvedValue({ ...KEY, key: "tdmm_ROTATEDSECRET" });
    renderCard();
    await screen.findByText("Home Assistant");
    fireEvent.click(screen.getByRole("button", { name: "Rotate" }));
    expect(postMock).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Rotate" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/settings/api-keys/1/rotate"));
    expect(await screen.findByLabelText("New API key")).toHaveTextContent("tdmm_ROTATEDSECRET");
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(await screen.findByLabelText("New API key")).toHaveTextContent("tdmm_ROTATEDSECRET");
    fireEvent.click(screen.getByRole("button", { name: /Done/ }));
    await waitFor(() => expect(screen.queryByLabelText("New API key")).not.toBeInTheDocument());
  });

  it("offers no Rotate on another user's key", async () => {
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path === "/printers" ? [] : [{ ...KEY, user_id: 2, username: "bob" }]),
    );
    renderCard();
    await screen.findByText("Home Assistant");
    expect(screen.queryByRole("button", { name: "Rotate" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeInTheDocument();
  });

  it("offers no Rotate on an expired key", async () => {
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path === "/printers" ? [] : [{ ...KEY, expires_at: "2020-01-01T00:00:00Z" }]),
    );
    renderCard();
    await screen.findByText("Home Assistant");
    expect(screen.queryByRole("button", { name: "Rotate" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeInTheDocument();
  });

  it("revokes a key", async () => {
    deleteMock.mockResolvedValue(undefined);
    renderCard();
    await screen.findByText("Home Assistant");
    fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
    expect(deleteMock).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith("/settings/api-keys/1"));
  });

  it("offers Extend on the owner's unexpired keys that have an expiry", async () => {
    const days = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString();
    getMock.mockImplementation((path: string) =>
      Promise.resolve(
        path === "/printers"
          ? []
          : [
              { ...KEY, expires_at: days(60) },
              { ...KEY, id: 2, label: "Never" },
              { ...KEY, id: 3, label: "Bobs", user_id: 2, expires_at: days(5) },
              { ...KEY, id: 4, label: "Gone", expires_at: "2020-01-01T00:00:00Z" },
            ],
      ),
    );
    postMock.mockResolvedValue(KEY);
    renderCard();
    await screen.findByText("Home Assistant");
    fireEvent.click(screen.getByRole("button", { name: "Extend" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("option", { name: "30 days" })).toBeDisabled();
    expect(within(dialog).getByLabelText("Extend by")).toHaveValue("90");
    fireEvent.click(within(dialog).getByRole("button", { name: "Extend" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/settings/api-keys/1/extend", { expires_in_days: 90 }));
  });

  it("says when no choice would be later than the current expiry", async () => {
    const far = new Date(Date.now() + 400 * 86_400_000).toISOString();
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path === "/printers" ? [] : [{ ...KEY, expires_at: far }]),
    );
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Extend" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/would be later/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Extend" })).toBeDisabled();
  });

  it("says why an extension failed", async () => {
    const soon = new Date(Date.now() + 86_400_000 * 2).toISOString();
    getMock.mockImplementation((path: string) =>
      Promise.resolve(path === "/printers" ? [] : [{ ...KEY, expires_at: soon }]),
    );
    postMock.mockRejectedValue(new ApiError(409, "key has expired"));
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Extend" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Extend" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("key has expired");
  });
});

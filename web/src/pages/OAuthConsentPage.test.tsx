import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { OAuthConsentPage } from "@/pages/OAuthConsentPage";

const { getMock, postMock, me, framed } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  me: { current: {} as Record<string, unknown> },
  framed: { current: false },
}));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});
vi.mock("@/api/auth", () => ({
  useAuth: () => ({ data: me.current }),
  useLogout: () => ({ mutate: (_: unknown, o: { onSuccess: () => void }) => o.onSuccess(), isPending: false }),
}));
vi.mock("@/lib/framed", () => ({ isFramed: () => framed.current }));

const REQUEST = {
  id: "abc",
  client_host: "tool.example.com",
  client_name: "Good\u202E <b>Tool</b>",
  redirect_host: "127.0.0.1",
  loopback: true,
  expires_at: "2027-01-01T00:00:00Z",
  user: { username: "sam" },
  nonce: "n1",
  areas: [
    { scope: "library", requested: true, allowed: true, required: true },
    { scope: "profiles", requested: true, allowed: true, required: false },
    { scope: "inventory", requested: false, allowed: true, required: false },
    { scope: "slice", requested: true, allowed: false, required: false },
  ],
};

const assign = vi.fn();

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <OAuthConsentPage />
    </QueryClientProvider>,
  );
}

describe("OAuthConsentPage", () => {
  beforeEach(() => {
    getMock.mockReset().mockResolvedValue(REQUEST);
    postMock.mockReset().mockResolvedValue({ redirect_to: "http://127.0.0.1:1234/cb?code=x" });
    assign.mockReset();
    me.current = { id: 1 };
    framed.current = false;
    vi.stubGlobal("location", { pathname: "/oauth/consent", search: "?request=abc", assign });
  });

  it("shows the host as headline, the name as plain cleaned text and the warning", async () => {
    renderPage();
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("tool.example.com wants to connect");
    expect(screen.getByText("Good <b>Tool</b>")).toBeInTheDocument();
    expect(screen.getByText(/Any program here could ask/)).toBeInTheDocument();
    expect(screen.getByText("It can't print, queue or delete files.")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Manage your models" })).toBeDisabled();
    expect(screen.getByRole("switch", { name: "Manage your models" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Edit your spools and hardware" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Slice your models" })).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "Slice your models" })).toBeDisabled();
  });

  it.each([
    ["tool.example.com", "other.example.net", false, true],
    ["www.example.com", "example.com", false, false],
    ["tool.example.com", "tool.example.com", false, false],
    ["tool.example.com", "127.0.0.1", true, false],
  ])("notes a return host that differs: %s to %s", async (client_host, redirect_host, loopback, noted) => {
    getMock.mockResolvedValue({ ...REQUEST, client_host, redirect_host, loopback });
    renderPage();
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByText(/but you'll be sent back to/) !== null).toBe(noted);
  });

  it("sends the switched-on areas and follows the redirect", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("switch", { name: "Edit your spools and hardware" }));
    fireEvent.click(screen.getByRole("button", { name: "Allow" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("http://127.0.0.1:1234/cb?code=x"));
    expect(postMock).toHaveBeenCalledWith("/oauth/requests/abc/decision", {
      allow: true,
      nonce: "n1",
      scopes: ["library", "profiles"],
    });
    expect(screen.getByRole("heading", { name: "Allowed" })).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("denies with no areas and refuses a non-web redirect", async () => {
    postMock.mockResolvedValue({ redirect_to: "javascript:alert(1)" });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Deny" }));
    expect(await screen.findByText("Something went wrong")).toBeInTheDocument();
    expect(postMock.mock.calls[0][1]).toEqual({ allow: false, nonce: "n1", scopes: [] });
    expect(assign).not.toHaveBeenCalled();
  });

  it("signs out and comes back for another account", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Not you?" }));
    expect(assign).toHaveBeenCalledWith("/login?redirect=%2Foauth%2Fconsent%3Frequest%3Dabc");
  });

  it.each([
    [new ApiError(404, "gone"), "This request has expired"],
    [new ApiError(502, "nope"), "Couldn't check this tool"],
    [new ApiError(403, "enroll_2fa"), "Set up two-factor sign-in first"],
    [new ApiError(500, "boom"), "Something went wrong"],
  ])("explains %s", async (error, title) => {
    getMock.mockRejectedValue(error);
    renderPage();
    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allow" })).not.toBeInTheDocument();
  });

  it("says when it was already answered, and when the answer was refused", async () => {
    postMock.mockRejectedValueOnce(new ApiError(403, "bad nonce")).mockRejectedValueOnce(new ApiError(409, "done"));
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Allow" }));
    expect(await screen.findByText(/Couldn't confirm it was you/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Allow" }));
    expect(await screen.findByRole("heading", { name: "Already answered" })).toBeInTheDocument();
  });

  it("asks nothing when 2FA setup is pending", () => {
    me.current = { id: 1, must_enroll_2fa: true };
    renderPage();
    expect(screen.getByRole("heading", { name: "Set up two-factor sign-in first" })).toBeInTheDocument();
    expect(getMock).not.toHaveBeenCalled();
  });

  it("refuses to draw inside a frame", () => {
    framed.current = true;
    renderPage();
    expect(screen.getByRole("heading", { name: "Can't show this here" })).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(getMock).not.toHaveBeenCalled();
  });
});

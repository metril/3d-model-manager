import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { TopBar } from "@/components/shell/TopBar";

const { getMock, route } = vi.hoisted(() => ({ getMock: vi.fn(), route: { pathname: "/", id: "2" } }));
vi.mock("@tanstack/react-router", () => ({
  useLocation: () => ({ pathname: route.pathname }),
  useParams: () => ({ id: route.id }),
  useRouter: () => ({ history: { back: vi.fn() } }),
}));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock } };
});
vi.mock("@/components/shell/PlugSwitchbar", () => ({ PlugSwitchbar: () => null }));
vi.mock("@/components/shell/UpdateBadge", () => ({ UpdateBadge: () => null }));

function renderAt(pathname: string) {
  route.pathname = pathname;
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TopBar onOpenPalette={vi.fn()} onOpenMobileNav={vi.fn()} />
    </QueryClientProvider>,
  );
}

describe("TopBar breadcrumb", () => {
  beforeEach(() => {
    getMock.mockReset().mockImplementation((path: string) =>
      Promise.resolve(path === "/projects/2" ? { id: 2, name: "Robot arm" } : [{ id: 2, name: "A1 Mini" }]),
    );
  });

  it("names the project on a project page, not the printer with the same id", async () => {
    renderAt("/projects/2");
    expect(await screen.findByText("Projects / Robot arm")).toBeInTheDocument();
    expect(screen.queryByText(/A1 Mini/)).not.toBeInTheDocument();
  });

  it("names the printer on a printer page", async () => {
    renderAt("/printers/2");
    expect(await screen.findByText("Print / A1 Mini")).toBeInTheDocument();
  });
});

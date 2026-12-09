import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SliceDialog } from "@/components/slice/SliceDialog";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});
vi.mock("sonner", () => ({ toast: { custom: vi.fn(), dismiss: vi.fn(), error: vi.fn(), success: vi.fn() } }));
vi.mock("@tanstack/react-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-router")>()),
  useNavigate: () => vi.fn(),
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));
vi.mock("@/api/auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/auth")>()),
  useAuth: () => ({ can: () => true }),
}));

const FILE = { id: 5, rel_path: "parts/case.3mf" };

function host() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <SliceDialog open onOpenChange={() => {}} file={FILE} />
    </QueryClientProvider>
  );
}

let printers: unknown[] = [];

function mockApi(embedded: unknown) {
  getMock.mockImplementation((path: string) => {
    if (path === "/printers") return Promise.resolve(printers);
    if (path.startsWith("/recipes")) {
      return Promise.resolve([
        { id: 3, name: "Draft", process_profile_name: "0.28mm Extra Draft", process_layer_height_mm: 0.28 },
        { id: 4, name: "Fine", process_profile_name: "0.20mm Standard", process_layer_height_mm: 0.2 },
      ]);
    }
    if (path === "/slicer/health") return Promise.resolve({ configured: true, ok: true });
    if (path === "/files/5") return Promise.resolve({ format: "3mf", embedded });
    return Promise.resolve(null);
  });
  postMock.mockResolvedValue({ id: "job-1" });
}

beforeEach(() => {
  printers = [];
  getMock.mockReset();
  postMock.mockReset();
});

const FILE_SETTINGS = {
  layer_height: 0.2,
  nozzle_mm: 0.4,
  print_settings_id: "0.20mm Standard @BBL X1C",
  printer_settings_id: "Bambu Lab P1S 0.4 nozzle",
  settings: { layer_height: 0.2, sparse_infill_density: "15%", wall_loops: 2 },
  filaments: [{ slot: 0, settings_id: "SUNLU PLA+ 2.0", type: "PLA", colour: "#f97316" }],
};

describe("SliceDialog settings panel", () => {
  it("defaults to the file's settings and slices without a recipe", async () => {
    mockApi(FILE_SETTINGS);
    render(host());
    expect(await screen.findByTestId("print-settings-banner")).toHaveTextContent("case.3mf settings · no overrides");
    fireEvent.click(screen.getByRole("button", { name: /^slice$/i }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][0]).toBe("/files/5/slice");
    const body = postMock.mock.calls[0][1] as Record<string, unknown>;
    expect(body).toMatchObject({ base: "file" });
    expect(body.recipe_id).toBeUndefined();
    expect(body.file_settings).toBeUndefined();
  });

  it("sends an override with the file base", async () => {
    mockApi(FILE_SETTINGS);
    render(host());
    fireEvent.click(await screen.findByRole("button", { name: "Override Infill density" }));
    fireEvent.change(screen.getByLabelText("Infill density"), { target: { value: "40" } });
    fireEvent.click(screen.getByRole("button", { name: /^slice$/i }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toMatchObject({ base: "file", overrides: { sparse_infill_density: "40%" } });
  });

  it("uses a recipe only after it is chosen explicitly, and flags a layer mismatch", async () => {
    mockApi(FILE_SETTINGS);
    render(host());
    fireEvent.click(await screen.findByRole("radio", { name: "Recipe" }));
    const draft = await screen.findByTestId("recipe-process-3");
    expect(draft).toHaveTextContent("Process: 0.28mm Extra Draft · 0.28 mm");
    expect(draft).toHaveTextContent("file uses 0.2 mm");
    expect(screen.getByRole("button", { name: /^slice$/i })).toBeDisabled();
    fireEvent.click(await screen.findByLabelText(/Draft/));
    fireEvent.click(screen.getByRole("button", { name: /^slice$/i }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toMatchObject({ recipe_id: 3, base: "recipe" });
  });

  it("blocks slicing when the file was set up for another nozzle", async () => {
    printers = [{ id: 1, name: "Mini", model: "P1S", nozzle_mm: 0.8 }];
    mockApi(FILE_SETTINGS);
    render(host());
    fireEvent.click(await screen.findByLabelText("Mini"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/0\.4 mm nozzle, the printer has 0\.8 mm/);
    expect(screen.getByRole("button", { name: /^slice$/i })).toBeDisabled();
  });

  it("shows the plain recipe list for a file with no embedded settings", async () => {
    mockApi(null);
    render(host());
    await screen.findByTestId("recipe-process-3");
    expect(screen.queryByTestId("print-settings-panel")).not.toBeInTheDocument();
  });
});

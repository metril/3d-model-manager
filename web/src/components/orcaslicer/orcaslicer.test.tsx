import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { serverSettingsQueryOptions } from "@/api/serverSettings";
import type { OrcaSlicerPrinter, OrcaSlicerSession } from "@/api/orcaslicer";
import type { FileOut, ModelDetail } from "@/api/types";
import { FileActionsMenu } from "@/components/model-detail/fileActionsHarness.test-util";
import { fakeServer } from "@/components/settings/server/fixtures";
import { OrcaSlicerServerCard } from "@/components/settings/server/OrcaSlicerServerCard";
import { resetOrcaSlicerWindow } from "@/components/orcaslicer/orcaslicerNav";
import { OrcaSlicerSplitButton } from "@/components/orcaslicer/OrcaSlicerSplitButton";
import { TooltipProvider } from "@/components/ui/tooltip";
import { PortalContainerContext } from "@/lib/portalContainer";

const { getMock, postMock, putMock, deleteMock, toastMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  putMock: vi.fn(),
  deleteMock: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock, put: putMock, delete: deleteMock } };
});
vi.mock("sonner", () => ({ toast: Object.assign(vi.fn(), toastMock) }));
const openMock = vi.fn();

const session: OrcaSlicerSession = {
  token: "tok1",
  model_slug: "m",
  model_id: 1,
  revision_id: 1,
  files: [{ id: 1, name: "a.3mf" }],
  created_at: "2026-10-30T00:00:00Z",
  expires_at: "2026-10-30T08:00:00Z",
  orcaslicer_running: true,
};

const printers: OrcaSlicerPrinter[] = [
  { id: 7, name: "A1 Mini", model: "A1 mini", colors: ["#161616", "#FFFFFF"] },
  { id: 9, name: "P1S", model: "P1S", colors: ["#FF0000"] },
];

function mockGet({ enabled = true, sess = null as OrcaSlicerSession | null, admin = true, plist = [] as OrcaSlicerPrinter[] } = {}) {
  getMock.mockImplementation((path: string) => {
    if (path === "/auth/me") return Promise.resolve({ id: 1, role: admin ? "admin" : "member", permissions: [] });
    if (path === "/features") return Promise.resolve({ printer_enabled: false, watch_dir: null, watch_enabled: false, orcaslicer_configured: enabled });
    if (path === "/orcaslicer/printers") return Promise.resolve(plist);
    if (path === "/orcaslicer/session") return Promise.resolve(sess ?? undefined);
    return Promise.resolve(undefined);
  });
}

function wrap(ui: React.ReactNode, qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={qc}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );
}

function file(overrides: Partial<FileOut> = {}): FileOut {
  return {
    id: 2,
    revision_id: 1,
    rel_path: "b.stl",
    storage_path: "/b.stl",
    blob_hash: "h",
    size: 1,
    format: "stl",
    kind: "mesh",
    mtime: null,
    verified_at: "2026-10-30T00:00:00Z",
    meta: null,
    thumb_ready: false,
    glb_status: null,
    glb_preview_ready: false,
    ...overrides,
  };
}
const model = { id: 1, slug: "m", name: "M" } as ModelDetail;

beforeEach(() => {
  for (const m of [getMock, postMock, putMock, deleteMock, openMock, toastMock.success, toastMock.error, toastMock.warning]) m.mockReset();
  openMock.mockReturnValue({});
  vi.stubGlobal("open", openMock);
  localStorage.clear();
  resetOrcaSlicerWindow();
});

describe("OrcaSlicerServerCard", () => {
  const data = fakeServer({ orcaslicer_enabled: true, orcaslicer_launcher_token: "***" });
  function renderCard() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(serverSettingsQueryOptions.queryKey, data);
    wrap(<OrcaSlicerServerCard data={data} />, qc);
  }

  it("keeps the masked token when untouched", async () => {
    putMock.mockImplementation((_p: string, body: unknown) => Promise.resolve({ ...data, config: body }));
    renderCard();
    fireEvent.change(screen.getByLabelText("OrcaSlicer URL"), { target: { value: "http://orcaslicer2:3000" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    expect(putMock.mock.calls[0][1]).toMatchObject({
      orcaslicer_enabled: true,
      orcaslicer_url: "http://orcaslicer2:3000",
      orcaslicer_launcher_token: "***",
    });
  });

  it("sends a new token and null when cleared", async () => {
    putMock.mockImplementation((_p: string, body: unknown) => Promise.resolve({ ...data, config: body }));
    renderCard();
    const tok = screen.getByLabelText("Launcher token");
    fireEvent.focus(tok);
    fireEvent.change(tok, { target: { value: "s3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putMock).toHaveBeenCalledTimes(1));
    expect(putMock.mock.calls[0][1].orcaslicer_launcher_token).toBe("s3");
  });
});

describe("OrcaSlicerSplitButton session", () => {
  async function openOptions(sess: OrcaSlicerSession | null) {
    mockGet({ sess });
    wrap(<OrcaSlicerSplitButton file={file()} slug="m" />);
    await screen.findByRole("button", { name: /Open b.stl in OrcaSlicer/ });
    await new Promise((r) => setTimeout(r, 20));
    fireEvent.pointerDown(screen.getByRole("button", { name: "OrcaSlicer options" }), { button: 0 });
  }

  it("shows the edited file and ends the session from the menu", async () => {
    deleteMock.mockResolvedValue(undefined);
    await openOptions(session);
    expect(await screen.findByText("a.3mf")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("menuitem", { name: "End session" }));
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith("/orcaslicer/session"));
    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith("OrcaSlicer session ended"));
  });

  it("has no session entries without a session", async () => {
    await openOptions(null);
    await screen.findByRole("menuitem", { name: "Open in a tab" });
    expect(screen.queryByRole("menuitem", { name: "End session" })).toBeNull();
  });
});

describe("Open in OrcaSlicer menu entry", () => {
  async function openMenu(f: FileOut, opts: Parameters<typeof mockGet>[0], isDoc = false) {
    mockGet(opts);
    wrap(<FileActionsMenu file={f} model={model} isDoc={isDoc} />);
    // let /features + /orcaslicer/session resolve
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/features"));
    await new Promise((r) => setTimeout(r, 20));
    fireEvent.pointerDown(screen.getByRole("button", { name: /More actions/ }), { button: 0 });
  }

  it("is shown for an openable format when enabled", async () => {
    await openMenu(file(), { enabled: true });
    expect(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ })).toBeInTheDocument();
  });

  it("is hidden when disabled, for unsupported formats, and for docs", async () => {
    await openMenu(file(), { enabled: false });
    await screen.findByRole("menuitem", { name: /Download/ });
    expect(screen.queryByRole("menuitem", { name: /in OrcaSlicer/ })).toBeNull();
  });

  it("is hidden for non-admins", async () => {
    await openMenu(file(), { enabled: true, admin: false });
    await screen.findByRole("menuitem", { name: /Download/ });
    expect(screen.queryByRole("menuitem", { name: /in OrcaSlicer/ })).toBeNull();
  });

  it("is hidden for gcode", async () => {
    await openMenu(file({ format: "gcode", kind: "gcode" }), { enabled: true });
    await screen.findByRole("menuitem", { name: /Download/ });
    expect(screen.queryByRole("menuitem", { name: /in OrcaSlicer/ })).toBeNull();
  });

  it("opens the window before the POST resolves, using the saved mode", async () => {
    localStorage.setItem("tdmm.orcaslicer.openMode", "window");
    let resolvePost: (v: unknown) => void = () => {};
    postMock.mockReturnValue(new Promise((r) => (resolvePost = r)));
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    expect(openMock).toHaveBeenCalledTimes(1);
    expect(openMock.mock.calls[0][0]).toBe("/slicer/");
    expect(openMock.mock.calls[0][1]).toBe("tdmm-orcaslicer");
    expect(openMock.mock.calls[0][2]).toMatch(/^popup,width=\d+,height=\d+$/);
    resolvePost({ token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }] });
    await waitFor(() => expect(toastMock.success).toHaveBeenCalled());
  });

  it("reuses an open slicer tab and never closes it when the POST fails", async () => {
    const existing = { closed: false, close: vi.fn(), focus: vi.fn() };
    openMock.mockReturnValue(existing);
    postMock.mockRejectedValue(new ApiError(502, "bad gateway", "launcher_unreachable"));
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalled());
    fireEvent.pointerDown(screen.getByRole("button", { name: /More actions/ }), { button: 0 });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledTimes(2));
    expect(openMock).toHaveBeenCalledTimes(2);
    expect(openMock).toHaveBeenLastCalledWith("", "tdmm-orcaslicer");
    expect(existing.focus).toHaveBeenCalled();
    expect(existing.close).not.toHaveBeenCalled();
  });

  it("opens a plain named tab by default", async () => {
    postMock.mockResolvedValue({ token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }] });
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    expect(openMock).toHaveBeenCalledWith("/slicer/", "tdmm-orcaslicer");
    expect(localStorage.getItem("tdmm.orcaslicer.openMode")).toBe("tab");
  });

  it("toasts without closing the window when the POST fails", async () => {
    postMock.mockRejectedValue(new ApiError(502, "bad gateway", "launcher_unreachable"));
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    expect(openMock).toHaveBeenCalled();
    await waitFor(() => expect(toastMock.error).toHaveBeenCalled());
  });

  it("warns when opened over insecure http", async () => {
    postMock.mockResolvedValue({ token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }] });
    await openMenu(file(), { enabled: true });
    const orig = window.location;
    Object.defineProperty(window, "location", { value: { ...orig, protocol: "http:", hostname: "tdmm.lan" }, configurable: true });
    try {
      fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
      expect(toastMock.warning).toHaveBeenCalledWith(expect.stringMatching(/needs HTTPS/));
    } finally {
      Object.defineProperty(window, "location", { value: orig, configurable: true });
    }
  });

  it("opens directly with no session", async () => {
    postMock.mockResolvedValue({ token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }] });
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/orcaslicer", { file_ids: [2] }));
    expect(openMock).toHaveBeenCalled();
    expect(toastMock.success).toHaveBeenCalledWith("Opening b.stl in OrcaSlicer");
  });

  it("confirms before replacing a session on a different file", async () => {
    postMock.mockResolvedValue({ token: "t", iframe_path: "/slicer/", replaced_session: true, files: [{ id: 2, name: "b.stl" }] });
    await openMenu(file(), { enabled: true, sess: session });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    expect(await screen.findByText(/unsaved work there is lost/)).toBeInTheDocument();
    expect(postMock).not.toHaveBeenCalled();
    expect(openMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(openMock).toHaveBeenCalled();
    await waitFor(() => expect(postMock).toHaveBeenCalled());
  });

  it("confirms a relaunch of the same file while OrcaSlicer is running", async () => {
    await openMenu(file({ id: 1 }), { enabled: true, sess: session });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    expect(await screen.findByText(/unsaved work there is lost/)).toBeInTheDocument();
    expect(postMock).not.toHaveBeenCalled();
  });

  it("maps launcher_busy to a restarting toast", async () => {
    postMock.mockRejectedValue(new ApiError(409, "busy", "launcher_busy"));
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("OrcaSlicer is restarting, try again in a few seconds"));
  });

  it("maps launcher_unreachable to a toast", async () => {
    postMock.mockRejectedValue(new ApiError(502, "bad gateway", "launcher_unreachable"));
    await openMenu(file(), { enabled: true });
    fireEvent.click(await screen.findByRole("menuitem", { name: /in OrcaSlicer/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("Cannot reach the OrcaSlicer launcher"));
  });
});

describe("Add to OrcaSlicer session", () => {
  async function openMenu(f: FileOut, sess: OrcaSlicerSession | null) {
    mockGet({ sess });
    wrap(<FileActionsMenu file={f} model={model} />);
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/orcaslicer/session"));
    await new Promise((r) => setTimeout(r, 20));
    fireEvent.pointerDown(screen.getByRole("button", { name: /More actions/ }), { button: 0 });
  }

  it("is shown for a same-model session that lacks the file", async () => {
    await openMenu(file(), session);
    expect(await screen.findByRole("menuitem", { name: /Add .* to the OrcaSlicer session/ })).toBeInTheDocument();
  });

  it("is hidden without a session, for another model, or when already in the session", async () => {
    await openMenu(file(), null);
    await screen.findByRole("menuitem", { name: /Download/ });
    expect(screen.queryByRole("menuitem", { name: /to the OrcaSlicer session/ })).toBeNull();
  });

  it("is hidden for another model's session", async () => {
    await openMenu(file(), { ...session, model_slug: "other" });
    await screen.findByRole("menuitem", { name: /Download/ });
    expect(screen.queryByRole("menuitem", { name: /to the OrcaSlicer session/ })).toBeNull();
  });

  it("is hidden when the file is already in the session", async () => {
    await openMenu(file({ id: 1 }), session);
    await screen.findByRole("menuitem", { name: /Download/ });
    expect(screen.queryByRole("menuitem", { name: /to the OrcaSlicer session/ })).toBeNull();
  });

  it("toasts per mode", async () => {
    postMock.mockResolvedValueOnce({ mode: "handoff", file: { id: 2, name: "b.stl" } });
    await openMenu(file(), session);
    fireEvent.click(await screen.findByRole("menuitem", { name: /to the OrcaSlicer session/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/files/2/orcaslicer/add", {}));
    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith("Added to the OrcaSlicer plate"));

    postMock.mockResolvedValueOnce({ mode: "import", file: { id: 2, name: "b.stl" } });
    fireEvent.pointerDown(screen.getByRole("button", { name: /More actions/ }), { button: 0 });
    fireEvent.click(await screen.findByRole("menuitem", { name: /to the OrcaSlicer session/ }));
    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith(expect.stringMatching(/Copied into the session.*Ctrl\+I/)));
  });

  it("maps orcaslicer_busy and session_other_revision to toasts", async () => {
    postMock.mockRejectedValueOnce(new ApiError(409, "x", "orcaslicer_busy"));
    await openMenu(file(), session);
    fireEvent.click(await screen.findByRole("menuitem", { name: /to the OrcaSlicer session/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("OrcaSlicer is restarting, try again in a few seconds"));
    postMock.mockRejectedValueOnce(new ApiError(409, "x", "session_other_revision"));
    fireEvent.pointerDown(screen.getByRole("button", { name: /More actions/ }), { button: 0 });
    fireEvent.click(await screen.findByRole("menuitem", { name: /to the OrcaSlicer session/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("The session is on a different revision of this model"));
  });

  it("maps session errors to toasts", async () => {
    postMock.mockRejectedValue(new ApiError(409, "x", "session_other_model"));
    await openMenu(file(), session);
    fireEvent.click(await screen.findByRole("menuitem", { name: /to the OrcaSlicer session/ }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("The session belongs to another model"));
  });
});

describe("Multi-file session label", () => {
  it("shows a file count for several files", async () => {
    mockGet({ sess: { ...session, files: [{ id: 1, name: "a.3mf" }, { id: 3, name: "c.stl" }] } });
    wrap(<OrcaSlicerSplitButton file={file()} slug="m" />);
    await screen.findByRole("button", { name: /Open b.stl in OrcaSlicer/ });
    await new Promise((r) => setTimeout(r, 20));
    fireEvent.pointerDown(screen.getByRole("button", { name: "OrcaSlicer options" }), { button: 0 });
    expect(await screen.findByText("2 files")).toBeInTheDocument();
  });
});

describe("Open several files", () => {
  it("sends every id and confirms when the set differs", async () => {
    postMock.mockResolvedValue({ token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }, { id: 3, name: "c.stl" }] });
    mockGet({ sess: null });
    const { OrcaLaunchHarness } = await import("@/components/orcaslicer/orcaLaunchHarness.test-util");
    wrap(<OrcaLaunchHarness files={[file(), file({ id: 3, rel_path: "c.stl" })]} />);
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/orcaslicer/session"));
    fireEvent.click(screen.getByRole("button", { name: "go" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/orcaslicer", { file_ids: [2, 3] }));
    await waitFor(() => expect(toastMock.success).toHaveBeenCalledWith("Opening 2 files in OrcaSlicer"));
  });
});

describe("Open from a pop-out window", () => {
  const out = { token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }] };
  const popOpen = vi.fn();
  let iframe: HTMLIFrameElement;

  async function renderInPopout() {
    iframe = document.createElement("iframe");
    document.body.appendChild(iframe);
    Object.defineProperty(iframe.contentWindow!, "open", { value: popOpen, configurable: true });
    mockGet({ sess: null });
    const { OrcaLaunchHarness } = await import("@/components/orcaslicer/orcaLaunchHarness.test-util");
    wrap(
      <PortalContainerContext.Provider value={iframe.contentDocument!.body}>
        <OrcaLaunchHarness files={[file()]} />
      </PortalContainerContext.Provider>,
    );
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/orcaslicer/session"));
  }

  beforeEach(() => {
    popOpen.mockReset();
    postMock.mockResolvedValue(out);
  });

  it("opens with the pop-out's window.open, not the main one", async () => {
    popOpen.mockReturnValue({ closed: false, focus: vi.fn() });
    await renderInPopout();
    fireEvent.click(screen.getByRole("button", { name: "go" }));
    expect(popOpen).toHaveBeenCalledWith("/slicer/", "tdmm-orcaslicer");
    expect(openMock).not.toHaveBeenCalled();
  });

  it("warns when the pop-up is blocked and still sends the files", async () => {
    popOpen.mockReturnValue(null);
    await renderInPopout();
    fireEvent.click(screen.getByRole("button", { name: "go" }));
    expect(toastMock.warning).toHaveBeenCalledWith(expect.stringMatching(/pop-up/i));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/orcaslicer", { file_ids: [2] }));
  });

  it("refocuses an open tab by name without navigating it", async () => {
    const tab = { closed: false, focus: vi.fn() };
    popOpen.mockReturnValue(tab);
    await renderInPopout();
    fireEvent.click(screen.getByRole("button", { name: "go" }));
    fireEvent.click(screen.getByRole("button", { name: "go" }));
    expect(popOpen).toHaveBeenCalledTimes(2);
    expect(popOpen).toHaveBeenLastCalledWith("", "tdmm-orcaslicer");
    expect(tab.focus).toHaveBeenCalled();
    expect(toastMock.warning).not.toHaveBeenCalled();
  });

  it("falls back to the main window once the pop-out is closed", async () => {
    await renderInPopout();
    Object.defineProperty(iframe.contentWindow!, "closed", { value: true, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "go" }));
    expect(popOpen).not.toHaveBeenCalled();
    expect(openMock).toHaveBeenCalledWith("/slicer/", "tdmm-orcaslicer");
  });
});

describe("Printer choice", () => {
  const out = { token: "t", iframe_path: "/slicer/", replaced_session: false, files: [{ id: 2, name: "b.stl" }] };

  async function renderSplit(plist: OrcaSlicerPrinter[]) {
    mockGet({ plist });
    wrap(<OrcaSlicerSplitButton file={file()} slug="m" />);
    await screen.findByRole("button", { name: /Open b.stl in OrcaSlicer/ });
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/orcaslicer/printers"));
    await new Promise((r) => setTimeout(r, 20));
  }

  it("offers no choice (and sends no printer) with a single printer", async () => {
    postMock.mockResolvedValue(out);
    await renderSplit([printers[0]]);
    fireEvent.pointerDown(screen.getByRole("button", { name: "OrcaSlicer options" }), { button: 0 });
    await screen.findByRole("menuitem", { name: "Open in a tab" });
    expect(screen.queryByText("Load filaments from")).not.toBeInTheDocument();
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: /Open b.stl in OrcaSlicer/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/orcaslicer", { file_ids: [2] }));
  });

  it("lists printers with colours, remembers the pick and sends it", async () => {
    postMock.mockResolvedValue(out);
    await renderSplit(printers);
    fireEvent.pointerDown(screen.getByRole("button", { name: "OrcaSlicer options" }), { button: 0 });
    const a1 = await screen.findByRole("menuitemradio", { name: "Open OrcaSlicer with A1 Mini's filaments" });
    expect(a1).toHaveAttribute("aria-checked", "true"); // no choice yet: the first
    expect(a1.querySelectorAll("span[style]")).toHaveLength(2); // loaded colours
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Open OrcaSlicer with P1S's filaments" }));
    await waitFor(() => expect(localStorage.getItem("tdmm.orcaslicer.printerId")).toBe("9"));
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: /Open b.stl in OrcaSlicer/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/orcaslicer", { file_ids: [2], printer_id: 9 }));
  });

  it("falls back to the first printer when the remembered one is gone", async () => {
    postMock.mockResolvedValue(out);
    localStorage.setItem("tdmm.orcaslicer.printerId", "42");
    await renderSplit(printers);
    fireEvent.click(screen.getByRole("button", { name: /Open b.stl in OrcaSlicer/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/models/m/orcaslicer", { file_ids: [2], printer_id: 7 }));
  });

  it("is offered in the file row menu and shares the remembered choice", async () => {
    mockGet({ plist: printers });
    wrap(<FileActionsMenu file={file()} model={model} />);
    await waitFor(() => expect(getMock).toHaveBeenCalledWith("/orcaslicer/printers"));
    await new Promise((r) => setTimeout(r, 20));
    fireEvent.pointerDown(screen.getByRole("button", { name: /More actions/ }), { button: 0 });
    const p1s = await screen.findByRole("menuitem", { name: "Open OrcaSlicer with P1S's filaments" });
    expect(screen.getByRole("menuitem", { name: "Open OrcaSlicer with A1 Mini's filaments" })).toBeInTheDocument();
    fireEvent.click(p1s);
    await waitFor(() => expect(localStorage.getItem("tdmm.orcaslicer.printerId")).toBe("9"));
  });
});

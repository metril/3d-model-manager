import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buildCurl } from "@/components/api-docs/openapi";
import { ApiDocsPage } from "@/pages/ApiDocsPage";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));
vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, post: postMock } };
});
vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="/settings">{children}</a>,
}));

const op = (tag: string, scope: string, extra = {}) => ({
  tags: [tag],
  summary: `${tag} ${scope} route`,
  "x-scope": scope,
  responses: { "200": { description: "Fine" } },
  ...extra,
});
const printerParam = { name: "printer_id", in: "path", required: true, description: "Printer", schema: { type: "integer" } };

const DOC = {
  info: { version: "9.9.9" },
  tags: [{ name: "Printers" }, { name: "Queue and slicing" }, { name: "Library" }],
  paths: {
    "/api/ext/v2/brand-new/{thing}": {
      get: op("Printers", "read", { parameters: [{ name: "thing", in: "path", required: true, schema: { type: "string" } }] }),
    },
    "/api/ext/v2/printers/{printer_id}/stop": { post: op("Printers", "control", { parameters: [printerParam] }) },
    "/api/ext/v2/printers/{printer_id}/camera/stream": { get: op("Printers", "read", { parameters: [printerParam] }) },
    "/api/ext/v2/queue": {
      post: op("Queue and slicing", "queue", {
        requestBody: {
          content: {
            "application/json": { schema: { $ref: "#/components/schemas/Enqueue" }, example: { model_id: 12 } },
          },
        },
      }),
    },
    "/api/ext/v2/library/tags": { get: op("Library", "library") },
  },
  components: {
    schemas: {
      Enqueue: {
        type: "object",
        required: ["model_id"],
        properties: {
          model_id: { type: "integer", description: "Model to print" },
          printer_id: { anyOf: [{ type: "integer" }, { type: "null" }], description: "Printer to use" },
          copies: { type: "integer", minimum: 1, maximum: 50, default: 1, description: "Copies" },
        },
      },
    },
  },
};

const PRINTERS = [1, 2, 3, 4].map((id) => ({ id, name: `P${id}` }));
const SECRET = "tdmm_SECRET";
let info: { scopes: string[]; printer_ids: number[] | null; expires_at: string | null };
let ping: () => Promise<Response>;
const fetchMock = vi.fn();

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
const calls = () => fetchMock.mock.calls.map(([url]) => String(url));

beforeEach(() => {
  info = { scopes: ["read", "queue", "control"], printer_ids: null, expires_at: null };
  ping = () => Promise.resolve(json({ ok: true, key: info }));
  getMock.mockReset().mockResolvedValue(PRINTERS);
  postMock.mockReset();
  fetchMock.mockReset().mockImplementation((url: string) => {
    if (url.endsWith("openapi.json")) return Promise.resolve(json(DOC));
    if (url.endsWith("/ping")) return ping();
    return Promise.resolve(json({ id: 87 }, 201));
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <ApiDocsPage />
    </QueryClientProvider>,
  );
  await screen.findByRole("button", { name: /brand-new/ });
  await waitFor(() => expect(getMock).toHaveBeenCalled());
  return { ...view, client };
}

async function paste(value = SECRET) {
  const input = screen.getByLabelText("API key");
  fireEvent.paste(input);
  await act(async () => {
    fireEvent.change(input, { target: { value } });
  });
}

const row = (name: RegExp) => screen.getByRole("button", { name });
const open = (name: RegExp) => {
  fireEvent.click(row(name));
  return within(row(name).closest("li")!);
};
const send = (scope: ReturnType<typeof open>) => scope.getByRole("button", { name: "Send" });
const chips = () =>
  within(screen.getByRole("list", { name: "Scopes this key has" }))
    .getAllByRole("listitem")
    .map((li) => li.firstElementChild!.getAttribute("data-state") === "held");

describe("ApiDocsPage", () => {
  it("renders every route from the schema, Library closed", async () => {
    await renderPage();
    expect(screen.getByText(/Version 9\.9\.9/)).toBeInTheDocument();
    expect(row(/brand-new/)).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("button", { name: /^Printers/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: /^Library/ })).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: /library\/tags/ })).not.toBeInTheDocument();
  });

  it("shows fields, common ones first, and follows the inputs in curl", async () => {
    await renderPage();
    const queue = open(/\/queue/);
    expect(queue.getByText("Model to print")).toBeVisible();
    expect(queue.getByText("Copies").closest("details")).not.toBeNull();
    expect(queue.getByText(/1 to 50, default 1/)).toBeInTheDocument();
    fireEvent.change(queue.getByLabelText("Request body"), { target: { value: `{"model_id": 5, "note": "it's"}` } });
    const curl = queue.getByText(/^curl /).textContent!;
    expect(curl).toContain("-X POST");
    expect(curl).toContain(`-H "X-API-Key: $KEY"`);
    expect(curl).toContain(`"note":"it'\\''s"`);
  });

  it("checks a pasted key, marks the chips and never keeps the secret elsewhere", async () => {
    const set = vi.spyOn(Storage.prototype, "setItem");
    const { client } = await renderPage();
    expect(screen.getByText("No key yet.")).toBeInTheDocument();
    expect(chips()).toEqual([false, false, false, false, false]);
    const queue = open(/\/queue/);
    expect(queue.getByText("Needs a key")).toBeInTheDocument();
    await paste();
    expect(screen.getByText(/All printers\./)).toBeInTheDocument();
    expect(chips()).toEqual([true, true, true, false, false]);
    const [, init] = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/ping"))!;
    expect(init).toMatchObject({ credentials: "omit", headers: { "X-API-Key": SECRET } });
    expect(queue.getByText(/^curl /).textContent).not.toContain(SECRET);
    expect(calls().join()).not.toContain(SECRET);
    expect(JSON.stringify(client.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]))).not.toContain(SECRET);
    expect(set.mock.calls.join()).not.toContain(SECRET);
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByText("No key yet.")).toBeInTheDocument();
    set.mockRestore();
  });

  it.each([
    ["wrong", () => Promise.resolve(json({}, 401)), /doesn't work/],
    [
      "expired",
      () => Promise.resolve(json({}, 401, { "X-API-Key-Expired": "2026-12-20T12:00:00Z" })),
      /expired on Dec 20, 2026/,
    ],
    ["rate limited", () => Promise.resolve(json({}, 429)), /Couldn't check/],
    ["unreachable", () => Promise.reject(new TypeError("offline")), /Couldn't check/],
  ])("reports a %s key", async (_, answer, message) => {
    ping = answer;
    await renderPage();
    const queue = open(/\/queue/);
    await paste();
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(queue.getByText("Needs a working key")).toBeInTheDocument();
    expect(send(queue)).toBeDisabled();
  });

  it("flips to expired while the page is open", async () => {
    await renderPage();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
    info.expires_at = new Date(Date.now() + 60_000).toISOString();
    await paste();
    expect(screen.getByText(/Expires in 1 minute/)).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(60_000));
    expect(screen.getByText(/This key expired on/)).toBeInTheDocument();
    expect(chips()).toEqual([false, false, false, false, false]);
  });

  it("disables Send with a reason", async () => {
    info.scopes = ["read", "profiles", "files"];
    await renderPage();
    await paste();
    expect(screen.getByText(/Also has 2 scopes that only work for AI tools/)).toBeInTheDocument();
    expect(open(/\/queue/).getByText("This key lacks queue")).toBeInTheDocument();
    const thing = open(/brand-new/);
    expect(thing.getByText("Fill in thing")).toBeInTheDocument();
    fireEvent.change(thing.getByLabelText(/thing/), { target: { value: "a b" } });
    expect(send(thing)).toBeEnabled();
    expect(thing.getByText(/^curl /).textContent).toContain("/brand-new/a%20b'");
  });

  it("disables Send on invalid JSON", async () => {
    await renderPage();
    await paste();
    const queue = open(/\/queue/);
    fireEvent.change(queue.getByLabelText("Request body"), { target: { value: "{" } });
    expect(queue.getByText("The body isn't valid JSON")).toBeInTheDocument();
    expect(send(queue)).toBeDisabled();
    fireEvent.click(queue.getByRole("button", { name: "Reset" }));
    expect(send(queue)).toBeEnabled();
  });

  it("requires a covered printer on POST /queue and keeps the body in step", async () => {
    info.printer_ids = [2, 3];
    await renderPage();
    await paste();
    expect(screen.getByText(/Only P2 and P3\./)).toBeInTheDocument();
    const queue = open(/\/queue/);
    const picker = queue.getByLabelText("Printer");
    const body = queue.getByLabelText<HTMLTextAreaElement>("Request body");
    expect(within(picker).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose a printer", "P2", "P3"]);
    expect(send(queue)).toBeDisabled();
    fireEvent.change(picker, { target: { value: "3" } });
    expect(JSON.parse(body.value)).toEqual({ model_id: 12, printer_id: 3 });
    expect(send(queue)).toBeEnabled();
    fireEvent.change(body, { target: { value: `{"printer_id": 2}` } });
    expect(picker).toHaveValue("2");
    fireEvent.change(body, { target: { value: `{"printer_id": 4}` } });
    expect(send(queue)).toBeDisabled();
    fireEvent.change(picker, { target: { value: "2" } });
    await act(async () => {
      fireEvent.click(send(queue));
    });
    expect(queue.getByText(/201/)).toBeInTheDocument();
    const [, init] = fetchMock.mock.calls.at(-1)!;
    expect(init).toMatchObject({ method: "POST", credentials: "omit" });
    expect(postMock).not.toHaveBeenCalled();
  });

  it("names many printers in a popover", async () => {
    info.printer_ids = [1, 2, 3];
    await renderPage();
    await paste();
    fireEvent.click(screen.getByRole("button", { name: "Only 3 of 4 printers" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("P1P2P3");
  });

  it("confirms before stopping, and offers no Send for the stream", async () => {
    await renderPage();
    await paste();
    const stop = open(/\/stop/);
    fireEvent.change(stop.getByLabelText(/printer_id/), { target: { value: "1" } });
    fireEvent.click(send(stop));
    expect(calls().some((u) => u.endsWith("/stop"))).toBe(false);
    await act(async () => {
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Send" }));
    });
    expect(calls().some((u) => u.endsWith("/printers/1/stop"))).toBe(true);
    const stream = open(/camera\/stream/);
    expect(stream.queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
    expect(stream.getByText(/^curl /)).toBeInTheDocument();
  });
});

describe("buildCurl", () => {
  it("quotes every value for a POSIX shell", () => {
    expect(
      buildCurl({ method: "PUT", url: "http://x/a?b='$(id)'", headers: { "If-Match": "a'b" }, file: "my 'file'.stl" }),
    ).toBe(
      [
        `curl -X PUT 'http://x/a?b='\\''$(id)'\\'''`,
        `-H "X-API-Key: $KEY"`,
        `-H 'If-Match: a'\\''b'`,
        `--data-binary '@my '\\''file'\\''.stl'`,
      ].join(" \\\n  "),
    );
  });
});

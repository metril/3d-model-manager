import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import type { DesignSource } from "@/api/designSources";
import type { FileOut, ModelDetail } from "@/api/types";
import { DesignSourceDialog } from "@/components/model-detail/explorer/DesignSourceDialog";
import { formError, toFields, toForm } from "@/components/model-detail/explorer/designSourceForm";

const { getMock, putMock, auth } = vi.hoisted(() => ({
  getMock: vi.fn(),
  putMock: vi.fn(),
  auth: { userId: 1 },
}));

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return { ...actual, api: { ...actual.api, get: getMock, put: putMock } };
});
vi.mock("@/api/auth", () => ({ useAuth: () => ({ data: { id: auth.userId }, can: (p: string) => p === "library:write" }) }));

const source: DesignSource = {
  marked: true,
  file_id: 5,
  path: "a.sc",
  version: 3,
  label: "SolidCraft source",
  tool: "SolidCraft",
  tool_version: null,
  design_name: null,
  units: "mm",
  url: "https://example.com/doc",
  notes: "",
  parameters: { count: 4 },
  extra: {},
  links: [],
};

const file = { id: 5, rel_path: "a.sc" } as FileOut;
const model = { slug: "m", created_by_user_id: 1, current_revision: { files: [file] } } as unknown as ModelDetail;

function open() {
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <DesignSourceDialog file={file} model={model} onClose={onClose} />
    </QueryClientProvider>,
  );
  return onClose;
}

beforeEach(() => {
  auth.userId = 1;
  getMock.mockReset().mockResolvedValue(source);
  putMock.mockReset();
});

describe("design source dialog", () => {
  it("creates with If-None-Match", async () => {
    getMock.mockResolvedValue(undefined);
    putMock.mockResolvedValue({ ...source, version: 1 });
    const onClose = open();
    fireEvent.change(await screen.findByLabelText("CAD tool"), { target: { value: "FreeCAD" } });
    expect(screen.queryByRole("button", { name: "Unmark as source" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(putMock).toHaveBeenCalledWith("/files/5/design-source", expect.objectContaining({ tool: "FreeCAD" }), {
      headers: { "If-None-Match": "*" },
    });
  });

  it("keeps the typed text on a conflict until the user reloads", async () => {
    putMock.mockRejectedValue(new ApiError(412, "the current version is 4"));
    open();
    const tool = await screen.findByLabelText("CAD tool");
    fireEvent.change(tool, { target: { value: "Mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const reload = await screen.findByRole("button", { name: "Reload" });
    expect(putMock.mock.calls[0][2]).toEqual({ headers: { "If-Match": '"v3"' } });
    expect(screen.getByLabelText("CAD tool")).toHaveValue("Mine");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    getMock.mockResolvedValue({ ...source, version: 4, tool: "Theirs" });
    fireEvent.click(reload);
    await waitFor(() => expect(screen.getByLabelText("CAD tool")).toHaveValue("Theirs"));
    expect(screen.queryByRole("button", { name: "Reload" })).toBeNull();
  });

  it("is read-only for others, with a safe link", async () => {
    auth.userId = 2;
    open();
    const link = await screen.findByRole("link", { name: "https://example.com/doc" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });
});

describe("design source form", () => {
  it("keeps the type of an untouched value", () => {
    const form = toForm(source);
    expect(toFields(form).parameters).toEqual({ count: 4 });
    expect(toFields({ ...form, parameters: [{ ...form.parameters[0], value: "5" }] }).parameters).toEqual({ count: "5" });
  });

  it("refuses what the server would", () => {
    const form = toForm(null);
    expect(formError({ ...form, url: "http://x" })).toBe("url");
    expect(formError({ ...form, extra: [{ id: 1, name: "", value: "v" }] })).toBe("noName");
    expect(formError({ ...form, links: [{ id: 1, path: "", part: "" }] })).toBe("noFile");
    expect(formError(form)).toBeNull();
  });
});

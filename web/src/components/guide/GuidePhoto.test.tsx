import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { FileOut } from "@/api/types";
import { GuidePhoto } from "@/components/guide/GuidePhoto";

afterEach(() => vi.unstubAllGlobals());

const show = (rel_path: string, thumb_ready: boolean) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <GuidePhoto file={{ id: 3, blob_hash: "h", rel_path, thumb_ready } as FileOut} caption="c" />
    </QueryClientProvider>,
  );

it("opens a photo through the inline thumbnail route", () => {
  show("a.jpg", true);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/api/blobs/h/thumb?size=1024");
});

it("draws SVG as a typed image, with nothing to open", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<svg/>")));
  show("a.svg", false);
  await waitFor(() =>
    expect(screen.getByRole("img").getAttribute("src")).toBe("data:image/svg+xml;charset=utf-8,%3Csvg%2F%3E"),
  );
  expect(screen.queryByRole("link")).toBeNull();
});

it("for printing, loads at once and leaves out a photo that fails", async () => {
  const onSettled = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <GuidePhoto file={{ id: 3, blob_hash: "h", rel_path: "a.jpg", thumb_ready: true } as FileOut} caption="c" onSettled={onSettled} />
    </QueryClientProvider>,
  );
  expect(screen.getByRole("img")).toHaveAttribute("loading", "eager");
  fireEvent.error(screen.getByRole("img"));
  await waitFor(() => expect(onSettled).toHaveBeenCalled());
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.getByText("c")).toBeInTheDocument();
});

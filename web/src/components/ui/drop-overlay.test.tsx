import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DropOverlay } from "@/components/ui/drop-overlay";
import { useFileDrop } from "@/hooks/useFileDrop";

describe("DropOverlay", () => {
  it("renders nothing while inactive and the title/hint while active", () => {
    const { rerender } = render(<DropOverlay active={false} title="Drop to add to rev 3" />);
    expect(screen.queryByTestId("drop-overlay")).not.toBeInTheDocument();
    rerender(<DropOverlay active title="Drop to add to rev 3" hint="Files go into Files" />);
    expect(screen.getByTestId("drop-overlay")).toHaveTextContent("Drop to add to rev 3");
    expect(screen.getByText("Files go into Files")).toBeInTheDocument();
  });
});

describe("useFileDrop", () => {
  const dt = (types: string[], files: File[] = []) => ({ types, files, items: undefined }) as unknown as DataTransfer;

  it("shows the overlay for OS file drags (depth-counted) and ignores in-app drags", () => {
    const { result } = renderHook(() => useFileDrop({ onFiles: vi.fn() }));
    act(() => result.current.dropProps.onDragEnter({ dataTransfer: dt(["application/x-tdmm-explorer"]) } as never));
    expect(result.current.dragging).toBe(false);

    act(() => result.current.dropProps.onDragEnter({ dataTransfer: dt(["Files"]) } as never));
    act(() => result.current.dropProps.onDragEnter({ dataTransfer: dt(["Files"]) } as never));
    act(() => result.current.dropProps.onDragLeave({ dataTransfer: dt(["Files"]) } as never));
    expect(result.current.dragging).toBe(true); // a child's leave must not clear it
    act(() => result.current.dropProps.onDragLeave({ dataTransfer: dt(["Files"]) } as never));
    expect(result.current.dragging).toBe(false);
  });

  it("hands dropped files to onFiles, but skips a drop a nested folder already handled", async () => {
    const onFiles = vi.fn();
    const { result } = renderHook(() => useFileDrop({ onFiles }));
    const file = new File(["x"], "a.stl");
    const preventDefault = vi.fn();
    await act(async () => {
      result.current.dropProps.onDrop({ dataTransfer: dt(["Files"], [file]), defaultPrevented: false, preventDefault } as never);
    });
    await vi.waitFor(() => expect(onFiles).toHaveBeenCalledWith([expect.objectContaining({ file })]));

    onFiles.mockClear();
    await act(async () => {
      result.current.dropProps.onDrop({ dataTransfer: dt(["Files"], [file]), defaultPrevented: true, preventDefault } as never);
    });
    expect(onFiles).not.toHaveBeenCalled();
    expect(result.current.dragging).toBe(false);
  });

  it("is inert when disabled", () => {
    const { result } = renderHook(() => useFileDrop({ onFiles: vi.fn(), disabled: true }));
    act(() => result.current.dropProps.onDragEnter({ dataTransfer: dt(["Files"]) } as never));
    expect(result.current.dragging).toBe(false);
    fireEvent.dragEnter(document.body);
  });
});

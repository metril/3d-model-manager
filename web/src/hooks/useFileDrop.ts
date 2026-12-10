import { useCallback, useRef, useState, type DragEvent } from "react";

import { resolveDroppedFiles, type DroppedFile } from "@/lib/droppedFiles";

/** True while the drag carries OS files (not an in-app drag such as a row move). */
export function hasFiles(dt: Pick<DataTransfer, "types"> | null | undefined): boolean {
  return !!dt && Array.from(dt.types).includes("Files");
}

export interface FileDropHandlers {
  onDragEnter: (event: DragEvent) => void;
  onDragOver: (event: DragEvent) => void;
  onDragLeave: (event: DragEvent) => void;
  onDrop: (event: DragEvent) => void;
}

/**
 * Whole-container OS file drop target. Spread `dropProps` on the container and render
 * `<DropOverlay active={dragging} />` inside it. Depth-counts enter/leave so child
 * elements don't flicker the overlay; in-app drags (no "Files" type) are ignored.
 * A nested target (e.g. a folder) that handles the drop itself should call `preventDefault`
 * (not `stopPropagation`): the container then just ends the drag state without re-handling it.
 */
export function useFileDrop({
  onFiles,
  disabled,
}: {
  onFiles: (files: DroppedFile[]) => void;
  disabled?: boolean;
}): { dragging: boolean; dropProps: FileDropHandlers; reset: () => void } {
  const [dragging, setDragging] = useState(false);
  const depth = useRef(0);

  const reset = useCallback(() => {
    depth.current = 0;
    setDragging(false);
  }, []);
  const onDragEnter = useCallback(
    (event: DragEvent) => {
      if (disabled || !hasFiles(event.dataTransfer)) return;
      depth.current += 1;
      setDragging(true);
    },
    [disabled],
  );
  const onDragOver = useCallback(
    (event: DragEvent) => {
      if (disabled || !hasFiles(event.dataTransfer)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    },
    [disabled],
  );
  const onDragLeave = useCallback(
    (event: DragEvent) => {
      if (disabled || !hasFiles(event.dataTransfer)) return;
      depth.current = Math.max(0, depth.current - 1);
      if (depth.current === 0) setDragging(false);
    },
    [disabled],
  );
  const onDrop = useCallback(
    (event: DragEvent) => {
      if (disabled || !hasFiles(event.dataTransfer)) return;
      // A nested target (a folder) that already handled the drop calls preventDefault.
      const handled = event.defaultPrevented;
      event.preventDefault();
      reset();
      if (handled) return;
      void resolveDroppedFiles(event.dataTransfer).then((files) => {
        if (files.length > 0) onFiles(files);
      });
    },
    [disabled, onFiles, reset],
  );

  return { dragging, dropProps: { onDragEnter, onDragOver, onDragLeave, onDrop }, reset };
}

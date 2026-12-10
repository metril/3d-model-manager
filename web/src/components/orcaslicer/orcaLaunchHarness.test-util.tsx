import { useOrcaSlicerLauncher } from "@/components/orcaslicer/useOrcaSlicerLauncher";
import type { FileOut } from "@/api/types";

/** Test harness: one button that launches the given files for model "m". */
export function OrcaLaunchHarness({ files }: { files: FileOut[] }) {
  const { launch, dialog } = useOrcaSlicerLauncher("m", true);
  return (
    <>
      <button type="button" onClick={() => launch(files)}>
        go
      </button>
      {dialog}
    </>
  );
}

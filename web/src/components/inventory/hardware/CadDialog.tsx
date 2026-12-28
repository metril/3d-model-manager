/** A part's drawn file in 3D, inside the plain shape, and how it sits, to be set
 * by hand. Imported lazily: three.js stays out of the main bundle. */
import { Component, Suspense, useMemo, useState, type ReactNode } from "react";
import * as THREE from "three";
import { Canvas } from "@react-three/fiber";
import { Bounds, OrbitControls, useGLTF } from "@react-three/drei";
import { useTranslation } from "react-i18next";

import { usePatchCad } from "@/api/hardware";
import type { HardwareCad, HardwareCadPose, HardwareOut, HardwareShape } from "@/api/types";
import { NumberInput } from "@/components/guide-editor/fields";
import { Button } from "@/components/ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormDialog } from "@/components/ui/form-dialog";
import { Label } from "@/components/ui/label";
import { nativeSelectClass } from "@/components/ui/native-select";
import { failure, makerName } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import { DIRECTIONS, flipped, millimetres, pointUp, seatFor, turned, upOf } from "./cadPose";

/** The part's own shape, seen through, and the surface it sits on. Only its far
 * faces are drawn: near ones would lie on the file's and flicker through it. */
function Ghost({ shape }: { shape: HardwareShape }) {
  const radius = Math.max(1, ...shape.solids.flatMap((s) => (s.kind === "box" ? [s.size[0] / 2, s.size[1] / 2] : s.profile.map(([r]) => r))));
  const material = <meshStandardMaterial color="#2563eb" transparent opacity={0.3} depthWrite={false} side={THREE.BackSide} />;
  return (
    <group>
      {shape.solids.map((solid, i) =>
        solid.kind === "box" ? (
          <mesh key={i} position={[0, 0, solid.z]}>
            <boxGeometry args={solid.size} />
            {material}
          </mesh>
        ) : (
          // Lathes turn about y; the part's axis is z.
          <mesh key={i} rotation={[Math.PI / 2, 0, 0]}>
            <latheGeometry args={[solid.profile.map(([r, z]) => new THREE.Vector2(r, z)), solid.sides]} />
            {material}
          </mesh>
        ),
      )}
      <mesh>
        <ringGeometry args={[radius * 1.05, radius * 1.5, 48]} />
        <meshBasicMaterial color="#8b9099" transparent opacity={0.35} side={THREE.DoubleSide} />
      </mesh>
    </group>
  );
}

function Drawn({ url, pose, onLoad }: { url: string; pose: HardwareCadPose; onLoad: (scene: THREE.Object3D) => void }) {
  const { scene } = useGLTF(url);
  const object = useMemo(() => {
    const copy = scene.clone(true);
    const material = new THREE.MeshStandardMaterial({ color: "#9aa0a8", metalness: 0.2, roughness: 0.6, side: THREE.DoubleSide, flatShading: true });
    copy.traverse((child) => {
      if ((child as THREE.Mesh).isMesh) (child as THREE.Mesh).material = material;
    });
    return copy;
  }, [scene]);
  const ref = (node: THREE.Group | null) => {
    if (node) onLoad(scene);
  };
  return (
    <group ref={ref} position={pose.seat} quaternion={pose.rotation} scale={millimetres(pose.unit)}>
      <primitive object={object} />
    </group>
  );
}

class Failed extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export function CadDialog({ hardware, sourceId, onClose }: { hardware: HardwareOut; sourceId: number | null; onClose: () => void }) {
  const source = hardware.sources.find((s) => s.id === sourceId);
  const cad = sourceId === null ? hardware.cad : source?.cad;
  const { t } = useTranslation();
  // Gone or being converted again, as an event said.
  const ready = cad?.state === "ready" && cad.mesh_url && cad.pose;
  return ready ? (
    <Viewer key={cad.mesh_url} hardware={hardware} sourceId={sourceId} cad={cad} url={cad.mesh_url!} saved={cad.pose!} maker={source ? makerName(t, source) : null} onClose={onClose} />
  ) : (
    <FormDialog open onOpenChange={(open) => !open && onClose()} dirty={false}>
      <DialogHeader>
        <DialogTitle>{t("hardwarePage.view3d")}</DialogTitle>
        <DialogDescription>{t("hardwarePage.converting")}</DialogDescription>
      </DialogHeader>
      <DialogFooter showCloseButton />
    </FormDialog>
  );
}

function Viewer({
  hardware,
  sourceId,
  cad,
  url,
  saved,
  maker,
  onClose,
}: {
  hardware: HardwareOut;
  sourceId: number | null;
  cad: HardwareCad;
  url: string;
  saved: HardwareCadPose;
  maker: string | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const patch = usePatchCad(hardware.id);
  const [changed, setChanged] = useState<HardwareCadPose | null>(null);
  const [scene, setScene] = useState<THREE.Object3D | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pose = changed ?? saved;
  const locked = !cad.can_edit;
  const reason = locked ? t("hardwarePage.onlyAdder") : undefined;
  const up = upOf(pose.rotation);

  /** A new orientation moves the file, so it is seated afresh. */
  const orient = (next: Partial<HardwareCadPose>) => {
    const posed = { ...pose, ...next };
    setChanged(scene ? { ...posed, seat: seatFor(scene, posed, hardware.shape) } : posed);
  };

  return (
    <FormDialog open onOpenChange={(open) => !open && onClose()} dirty={changed !== null} busy={patch.isPending} className="sm:max-w-lg">
      <form
        className="grid min-w-0 gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (locked) return;
          // As it is shown is as it was checked, changed or not.
          patch.mutate(
            { ...pose, ...(sourceId !== null && { source_id: sourceId }) },
            { onSuccess: onClose, onError: (x) => setError(failure(x, t("hardwarePage.saveFailed"))) },
          );
        }}
      >
        <DialogHeader>
          <DialogTitle className="break-words">{cad.name}</DialogTitle>
          <DialogDescription className="break-words">{[hardware.name, maker].filter(Boolean).join(" · ")}</DialogDescription>
        </DialogHeader>
        <div className="h-[40svh] min-h-48 overflow-hidden rounded-lg border border-border bg-muted">
          <Failed fallback={<p className="p-4 text-destructive">{t("hardwarePage.viewFailed")}</p>}>
            <Canvas frameloop="demand" camera={{ position: [20, -30, 20], up: [0, 0, 1], fov: 35 }} aria-label={t("hardwarePage.view3d")} role="img">
              <ambientLight intensity={1.2} />
              <directionalLight position={[3, -4, 6]} intensity={1.8} />
              <Suspense fallback={null}>
                <Bounds fit clip observe margin={1.3}>
                  {hardware.shape && <Ghost shape={hardware.shape} />}
                  <Drawn url={url} pose={pose} onLoad={setScene} />
                </Bounds>
              </Suspense>
              <OrbitControls makeDefault />
            </Canvas>
          </Failed>
        </div>
        <p className="min-h-5 text-xs break-words text-muted-foreground">
          {[!cad.pose_sure && t("hardwarePage.checkPose"), cad.size_differs && t("hardwarePage.sizeDiffers")].filter(Boolean).join(" · ")}
        </p>
        <fieldset disabled={locked} className="grid min-w-0 gap-2" title={reason}>
          <div className="grid grid-cols-[5rem_minmax(0,1fr)] items-center gap-2">
            <span id="cad-up" className="text-muted-foreground">
              {t("hardwarePage.pointsUp")}
            </span>
            <div role="group" aria-labelledby="cad-up" className="flex flex-wrap gap-1">
              {DIRECTIONS.map((d) => (
                <Button key={d} type="button" size="sm" variant="outline" className={cn("w-9 px-0 uppercase", up === d && "bg-primary/20 font-bold underline")} aria-pressed={up === d} onClick={() => orient({ rotation: pointUp(d) })}>
                  {d}
                </Button>
              ))}
            </div>
            <span />
            <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" size="sm" className="w-[110px]" onClick={() => orient({ rotation: turned(pose.rotation) })}>
              {t("hardwarePage.turn")}
            </Button>
            <Button type="button" variant="outline" size="sm" className="w-[110px]" onClick={() => orient({ rotation: flipped(pose.rotation) })}>
              {t("hardwarePage.flip")}
            </Button>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Label htmlFor="cad-unit" className="w-20 text-muted-foreground">
              {t("hardwarePage.unit")}
            </Label>
            <select id="cad-unit" className={cn(nativeSelectClass, "w-[110px]")} value={pose.unit} onChange={(e) => orient({ unit: e.target.value as HardwareCadPose["unit"] })}>
              <option value="mm">mm</option>
              <option value="inch">{t("hardwarePage.inch")}</option>
            </select>
          </div>
          <div className="flex items-center gap-2">
            <Label htmlFor="cad-seat" className="w-20 text-muted-foreground">
              {t("hardwarePage.seatAt")}
            </Label>
            <NumberInput id="cad-seat" min={-100000} max={100000} unit="mm" value={pose.seat[2]} onValue={(z) => z !== null && setChanged({ ...pose, seat: [pose.seat[0], pose.seat[1], z] })} />
          </div>
        </fieldset>
        {locked && <p className="text-xs text-muted-foreground">{reason}</p>}
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <DialogFooter showCloseButton closeLabel={locked ? t("common.close") : t("common.cancel")}>
          <Button type="submit" disabled={locked || patch.isPending} title={reason}>
            {t("common.save")}
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}

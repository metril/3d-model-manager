/** The non-React half of `GuideDriver`: places the copies and flies the camera. */
import * as THREE from "three";
import type { RootState } from "@react-three/fiber";

import type { AssemblySceneModel } from "@/components/viewer/assembly/useAssemblyView";
import { poseToWorld, worldToPose, type WorldPose } from "@/components/viewer/guide/cameraPose";
import { easeInOut, samplePath } from "@/components/viewer/guide/guideMath";
import { prefersReducedMotion, type GuidePlayback } from "@/components/viewer/guide/playback";
import { fitDistance } from "@/components/viewer/refitGuard";
import type { GuideCamera, GuideVector } from "@/api/types";

const FLIGHT_MS = 700;
/** R3F's default perspective fov; an ortho zoom is read as that distance. */
const FOV = 75;
const HALF = Math.tan((FOV * Math.PI) / 360);

interface Orbit {
  target: THREE.Vector3;
  maxDistance: number;
  update: () => void;
  enableDamping?: boolean;
  addEventListener: (type: "start", fn: () => void) => void;
  removeEventListener: (type: "start", fn: () => void) => void;
}

interface Flight {
  from: WorldPose;
  to: WorldPose;
  start: number;
  ms: number;
}

/** A view that fits the action, looking the way the camera looks now. */
type Wanted = GuideCamera | "fit";

function createFlightState() {
  return {
    wanted: null as Wanted | null,
    /** Where the last flight left the camera, and in which step. */
    left: null as { step: string | undefined; position: THREE.Vector3; target: THREE.Vector3 } | null,
    /** The step whose view the person has taken over. */
    turned: null as string | null,
    /** When the wait for the new parts to load began. */
    waiting: null as number | null,
    flight: null as Flight | null,
    turn: new THREE.Quaternion(),
    step: new THREE.Quaternion(),
    target: new THREE.Vector3(),
    direction: new THREE.Vector3(),
    offset: [0, 0, 0] as GuideVector,
  };
}

export function createGuideDriver(
  playback: GuidePlayback,
  get: () => RootState,
  frame: { readonly current: THREE.Group | null },
) {
  const state = createFlightState();
  let model: AssemblySceneModel;
  let bounds: { refresh: () => unknown };

    function apply() {
      const group = frame.current;
      const current = model.guide;
      if (!group || !current) return;
      const progress = playback.getProgress();
      for (const child of group.children) {
        const motion = current.motions.get(Number(child.name));
        if (!motion) continue;
        const [x, y, z] = samplePath(motion.path, progress, state.offset);
        child.position.set(x, y, z);
      }
    }

    function currentPose(): WorldPose {
      const { camera, controls: ctl, size } = get();
      const orbit = ctl as unknown as Orbit;
      const offset = camera.position.clone().sub(orbit.target);
      const ortho = camera as THREE.OrthographicCamera;
      return {
        target: orbit.target.clone(),
        distance: ortho.isOrthographicCamera ? size.height / ortho.zoom / (2 * HALF) : offset.length(),
        direction: offset.normalize(),
        up: new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion),
      };
    }

    function place(target: THREE.Vector3, direction: THREE.Vector3, distance: number) {
      const { camera, controls: ctl, size } = get();
      const orbit = ctl as unknown as Orbit;
      orbit.target.copy(target);
      camera.position.copy(target).addScaledVector(direction, distance);
      const ortho = camera as THREE.OrthographicCamera;
      if (ortho.isOrthographicCamera) ortho.zoom = size.height / (2 * distance * HALF);
      camera.near = distance / 100;
      camera.far = distance * 100;
      camera.updateProjectionMatrix();
      orbit.maxDistance = distance * 10;
      camera.lookAt(target);
      orbit.update();
      camera.updateMatrixWorld();
    }

    /** `false` until the scene is measured. */
    function launch(wanted: Wanted): boolean {
      const group = frame.current;
      const current = model;
      const { camera, controls: ctl, size } = get();
      if (!group || !ctl || !current.box || size.height < 2) return false;
      group.updateWorldMatrix(true, false);
      // A drag still coasting would carry on after the flight, and read as the
      // person turning the view: it ends here.
      const orbit = ctl as unknown as Orbit;
      const damped = orbit.enableDamping;
      orbit.enableDamping = false;
      orbit.update();
      orbit.enableDamping = damped;
      let pose: GuideCamera;
      if (wanted === "fit") {
        const now = currentPose();
        const { direction, up } = worldToPose(
          now.target.clone().addScaledVector(now.direction, now.distance),
          now.target,
          now.up,
          group.matrixWorld,
        );
        // Looking down the world's up, only the screen's says which way round.
        pose = { direction, up: Math.abs(direction[2]) > 0.999 ? up : [0, 0, 1] };
      } else pose = wanted;
      // Without a guide action: the assembled box, back from Y-up.
      const { shift, box: all } = current;
      const box =
        current.guide?.bounds ??
        ({
          min: [all.min[0] - shift[0], shift[2] - all.max[2], all.min[1] - shift[1]],
          max: [all.max[0] - shift[0], shift[2] - all.min[2], all.max[1] - shift[1]],
        } as const);
      let { target, distance } = pose;
      if (!target || !distance) {
        const extent = { x: box.max[0] - box.min[0], y: box.max[1] - box.min[1], z: box.max[2] - box.min[2] };
        target ??= [(box.min[0] + box.max[0]) / 2, (box.min[1] + box.max[1]) / 2, (box.min[2] + box.max[2]) / 2];
        distance ??= fitDistance(extent, FOV, size.width / size.height);
      }
      const to = poseToWorld(
        { direction: pose.direction, up: pose.up ?? [0, 0, 1], target, distance },
        group.matrixWorld,
      );
      // Drops a fit still animating, which would pull against the flight.
      bounds.refresh();
      playback.setCameraOwned(true);
      camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion);
      state.flight = { from: currentPose(), to, start: performance.now(), ms: prefersReducedMotion() ? 0 : FLIGHT_MS };
      return true;
    }

    function fly(now: number) {
      const flight = state.flight;
      if (!flight) return;
      const { from, to } = flight;
      const t = flight.ms ? Math.min(1, (now - flight.start) / flight.ms) : 1;
      const k = easeInOut(t);
      const { camera } = get();
      state.turn.setFromUnitVectors(from.direction, to.direction);
      state.step.identity().slerp(state.turn, k);
      state.direction.copy(from.direction).applyQuaternion(state.step);
      state.target.lerpVectors(from.target, to.target, k);
      if (t < 1) camera.up.lerpVectors(from.up, to.up, k).normalize();
      else camera.up.copy(to.up);
      place(state.target, state.direction, from.distance + (to.distance - from.distance) * k);
      const orbit = get().controls as unknown as Orbit;
      state.left = { step: stepId(), position: camera.position.clone(), target: orbit.target.clone() };
      if (t >= 1) state.flight = null;
    }

    /** Hands the camera back, with the controls' own up. */
    function release() {
      state.wanted = null;
      state.flight = null;
      playback.setCameraOwned(false);
      get().camera.up.set(0, 1, 0);
    }

  function stepId(): string | undefined {
    const { actionId } = playback.getSnapshot();
    return model.guide?.actions.find((a) => a.action.id === actionId)?.step.id;
  }

  /** The camera is no longer where the guide put it. */
  function moved(): boolean {
    const { left } = state;
    const { camera, controls } = get();
    if (!left || !controls) return false;
    const slack = 1e-3 * left.position.distanceTo(left.target);
    return (
      camera.position.distanceTo(left.position) > slack ||
      (controls as unknown as Orbit).target.distanceTo(left.target) > slack
    );
  }

  /** A part being fitted has not loaded yet: don't play it unseen. */
  function loading(now: number): boolean {
    const motions = model.guide?.motions;
    const empty = frame.current?.children.some(
      (child) => motions?.get(Number(child.name))?.phase === "new" && child.children.length === 0,
    );
    if (!empty) state.waiting = null;
    else state.waiting ??= now;
    // A part that failed never arrives.
    return state.waiting !== null && now - state.waiting < 5000;
  }

  const camera = {
    getPose() {
      const group = frame.current;
      if (!group || !get().controls || !model.box) return null;
      group.updateWorldMatrix(true, false);
      const { target, direction, distance, up } = currentPose();
      const position = target.clone().addScaledVector(direction, distance);
      return worldToPose(position, target, up, group.matrixWorld);
    },
    flyTo(pose: GuideCamera) {
      state.flight = null;
      state.wanted = pose;
      get().invalidate();
    },
  };

  return {
    camera,
    release,
    /** Leaving the guide: the next visit frames afresh. */
    leave() {
      state.left = null;
      state.turned = null;
      release();
    },
    apply,
    update(next: AssemblySceneModel, fit: { refresh: () => unknown }) {
      model = next;
      bounds = fit;
    },
    /** A new run of an action: to its camera, or a fit of what it shows. A view
     * the person has turned is left alone until the step changes. */
    restart() {
      const step = stepId();
      if (state.left && state.left.step !== step) state.left = state.turned = null;
      else if (step && moved()) state.turned = step;
      if (state.turned !== step) state.turned = null;
      state.flight = null;
      state.wanted = model.guide?.camera ?? (state.turned ? null : "fit");
      get().invalidate();
    },
    frame() {
      const current = model.guide;
      const now = performance.now();
      if (state.wanted && launch(state.wanted)) state.wanted = null;
      fly(now);
      // Until React has caught up with a new run, the scene is the old action's.
      if (current && current.run === playback.getSnapshot().run) {
        // The camera arrives first, then the parts move.
        if (state.wanted || state.flight || loading(now)) playback.hold();
        else playback.tick(now, current.duration);
        // A tick can move on to the next action, whose motions come with the
        // next render: these would put the fitted part back.
        if (current.run === playback.getSnapshot().run) apply();
      }
      if ((current && playback.getSnapshot().playing) || state.flight) get().invalidate();
    },
  };
}

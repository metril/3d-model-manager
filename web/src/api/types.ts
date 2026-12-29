/**
 * Payload types for the `/api` backend, hand-mirrored from
 * `backend/app/schemas/*.py` (source of truth — keep in sync by hand, no
 * codegen per Task 8 decisions).
 */

import type { EmbeddedSettings } from "@/api/slicing";

// -- enums (backend/app/models/enums.py) -----------------------------------

export const BLOB_FORMATS = [
  "stl",
  "3mf",
  "obj",
  "step",
  "iges",
  "gcode_3mf",
  "gcode",
  "png",
  "jpg",
  "webp",
  // R13c: doc file kinds (`BlobKind.doc`).
  "pdf",
  "md",
  "txt",
  "docx",
  // P4 camera plan: timelapse video formats (`BlobKind.video`).
  "mp4",
  "avi",
  "other",
] as const;

export type BlobFormat = (typeof BLOB_FORMATS)[number];

export type BlobKind =
  | "mesh"
  | "cad"
  | "sliced"
  | "gcode"
  | "image"
  | "doc"
  | "video"
  | "other";

// -- models (backend/app/schemas/library.py) -------------------------------

export interface ModelCreate {
  name: string;
  description?: string | null;
}

export interface ModelPatch {
  name?: string;
  description?: string | null;
  cover_blob_hash?: string | null;
  review_state?: string | null;
  favorite?: boolean;
  // feat/import-fidelity T3: the soft-delete toggle -- `DELETE
  // /models/{slug}` is now a real hard delete, so archiving/unarchiving a
  // model is reversible PATCH traffic instead (both directions).
  is_archived?: boolean;
  // R13b: single category assignment -- `null` clears it.
  category_id?: number | null;
  // R13c: freeform key/value custom fields (`MetadataEditor`) and a
  // freeform print-tips note -- both `null` clear the field entirely.
  metadata?: Record<string, string> | null;
  print_tips?: string | null;
}

// `POST /models/{slug}/redownload` payload (feat/import-fidelity T3):
// re-fetches this model's files fresh from its original import source.
// `mode: "revision"` lands the fresh download as a new revision (old
// revision untouched); `mode: "replace"` overwrites the current revision's
// files in place. 409s when the model has no resolvable import source.
export interface ModelRedownloadIn {
  mode: "revision" | "replace";
}

// `POST /models/bulk` (Branch 4 Task 1): apply the same tag/favorite changes
// to every model in `ids` in one call.
export interface ModelBulkIn {
  ids: number[];
  add_tags?: string[];
  remove_tags?: string[];
  favorite?: boolean;
}

export interface ModelBulkOut {
  updated: number;
}

// `POST /models/bulk-delete` (Round 11 T1/T3): hard-deletes every model in
// `ids` in one call -- same route-ordering rationale as `/bulk` above.
export interface ModelBulkDeleteOut {
  deleted: number;
}

// Multi-backend storage (backend/app/schemas/library.py, Workstream C task
// C3/C4) -- `POST /models/{slug}/relocate` moves or replicates every file of
// a model onto another configured backend.
export interface ModelRelocateIn {
  target_backend_id: number;
  mode: "move" | "replicate";
}

// The DISTINCT storage backends holding a model's current-revision files
// (`files.backend_id`, PRIMARY location only -- see
// `app.services.library._model_backends_summary`).
export interface ModelBackendOut {
  id: number;
  name: string;
}

export interface ModelSummary {
  id: number;
  slug: string;
  name: string;
  description: string | null;
  tags: string[];
  tag_refs?: TagRef[];
  updated_at: string;
  created_at: string;
  file_count: number;
  formats: BlobFormat[];
  cover: string | null;
  // T2: the revision's own assembly-thumbnail render URL specifically
  // (`null` until that derivative is OK) -- independent of `cover` above,
  // which may show a site/user cover image instead even once the render is
  // also ready.
  render_url: string | null;
  print_time_s: number | null;
  has_sliced: boolean;
  source_site: string | null;
  review_state?: string | null;
  source_collection_id: number | null;
  source_collection_title: string | null;
  favorite: boolean;
  // Phase 6: card-level dims + file picks, computed per current revision
  // (backend/app/services/library.py `_gallery_aggregates`).
  dims_mm: number[] | null;
  best_slicer_file: FileOut | null;
  printable_file: FileOut | null;
  // R13b (categories): a model's single category, or `null` for uncategorized.
  // `category_id` mirrors it for cache-patching convenience; both come from
  // the same backend join and always agree.
  category_id?: number | null;
  category?: CategoryOut | null;
}

export interface GalleryPage {
  items: ModelSummary[];
  next_cursor: string | null;
}

// -- blob metadata / plates (backend/app/schemas/library.py, Task 7) -------

export interface PlateFilamentOut {
  type: string | null;
  color: string | null;
  used_m: number | null;
  used_g: number | null;
  /** 1-based extruder / filament slot number (as in the 3MF) when known. */
  slot?: number | null;
}

export interface PlateColourChange {
  z: number;
  slot: number | null;
  colour: string;
  /** "colour" = filament swap, "tool" = tool change; absent on old rows. */
  kind?: "colour" | "tool" | null;
}

export interface PlateOut {
  index: number;
  prediction_s: number | null;
  weight_g: number | null;
  est_cost: number | null;
  thumbnail_available: boolean;
  filaments: PlateFilamentOut[];
  /** Mid-print colour swaps (unsliced Bambu 3MFs). */
  colour_changes?: PlateColourChange[];
  /** Print pauses (manual filament swap); the model is not repainted at them. */
  pauses?: { z: number }[];
  /** Unsliced multi-plate projects: plate name, per-plate GLB, extents (mm), bed fit. */
  name?: string;
  has_glb?: boolean;
  bbox?: number[] | null;
  fits?: boolean | null;
  /** Bed size [x, y] + virtual-grid origin [x, y] (Z-up mm); null/absent on legacy rows. */
  bed?: number[] | null;
  origin?: number[] | null;
}

export interface BlobMetaOut {
  triangle_count: number | null;
  dims_mm: number[] | null;
  volume_cm3: number | null;
  surface_area_cm2: number | null;
  is_watertight: boolean | null;
  print_time_s: number | null;
  filament_g: number | null;
  filament_m: number | null;
  filament_types: string[] | null;
  layer_height: number | null;
  nozzle: number | null;
  printer_model: string | null;
  plate_count: number | null;
  layer_count: number | null;
  infill_pct: number | null;
  slicer: string | null;
  plates: PlateOut[] | null;
}

// `null` means the blob's format never produces a GLB at all, distinct from
// a GLB-format blob that simply hasn't been converted yet ("pending").
export type GlbStatus = "ok" | "pending" | "failed" | "unsupported";

// -- files / notes ----------------------------------------------------------

/** A part on a sliced print's plate; `file_id` is set when it matches a file in the revision. */
export interface FilePartOut {
  file_id: number | null;
  name: string;
  count: number;
}

export interface FileOut {
  id: number;
  revision_id: number;
  rel_path: string;
  storage_path: string;
  blob_hash: string;
  size: number;
  format: BlobFormat;
  kind: BlobKind;
  mtime: string | null;
  verified_at: string | null;
  waiting_for_storage?: boolean;
  meta: BlobMetaOut | null;
  thumb_ready: boolean;
  glb_status: GlbStatus | null;
  glb_preview_ready: boolean;
  tag_refs?: TagRef[];
  /** Import provenance (MakerWorld print-profile printers/plates). */
  source_meta?: SourceMeta | null;
  /** Embedded print settings; 3MFs only. */
  embedded?: EmbeddedSettings | null;
  /** Sliced prints: the parts on the plate. */
  parts?: FilePartOut[];
  /** Part files: ids of the prints (same revision) that contain them. */
  printed_in?: number[];
  /** "SolidCraft source" etc.; set when the file is a design source. */
  design_source_label?: string | null;
}

export interface SourceMeta {
  /** Made by a tool, and how: never picked automatically. */
  ai_made?: "slice" | "upload" | "copy";
  profile_id?: number | null;
  instance_id?: number | null;
  title?: string | null;
  /** From the 3MF itself (origin "3mf"). */
  design_id?: number | string | null;
  design_title?: string | null;
  description?: string | null;
  author?: string | null;
  origin?: string | null;
  /** Settings the slice actually used (read back from the output). */
  effective?: Record<string, unknown> | null;
  override_mismatch?: Record<string, unknown> | string[] | null;
  compat?: { model: string | null; product: string | null; nozzle: number | null }[];
  plates?: {
    index: number | null;
    name: string | null;
    thumb: string | null;
    prediction: number | null;
    weight: number | null;
  }[];
}

export interface NoteCreate {
  model_id: number;
  revision_id?: number | null;
  body: string;
}

export interface NotePatch {
  body: string;
}

export interface NoteOut {
  id: number;
  model_id: number;
  revision_id: number | null;
  body: string;
  created_by_user_id?: number | null;
  created_at: string;
  updated_at: string;
}

// -- revisions ----------------------------------------------------------

export interface RevisionCreate {
  name?: string | null;
  note?: string | null;
}

export interface RevisionSummary {
  id: number;
  model_id: number;
  number: number;
  name: string | null;
  note: string | null;
  dir_name: string;
  created_at: string;
  file_count: number;
}

export interface RevisionDetail {
  id: number;
  model_id: number;
  number: number;
  name: string | null;
  note: string | null;
  dir_name: string;
  created_at: string;
  files: FileOut[];
  notes: NoteOut[];
}

export interface ModelDetail {
  id: number;
  created_by_user_id?: number | null;
  created_by_username?: string | null;
  slug: string;
  name: string;
  description: string | null;
  source_url: string | null;
  source_site: string | null;
  source_author: string | null;
  source_license: string | null;
  source_collection_id: number | null;
  source_collection_title: string | null;
  imported_at: string | null;
  cover_blob_hash: string | null;
  is_archived: boolean;
  created_at: string;
  updated_at: string;
  tags: string[];
  tag_refs?: TagRef[];
  current_revision: RevisionDetail | null;
  notes: NoteOut[];
  review_state?: string | null;
  backends: ModelBackendOut[];
  favorite: boolean;
  // Branch 5 Task 1 print-history aggregates -- zero-state is
  // `print_count: 0, last_printed_at: null` for a model with no logged prints.
  print_count: number;
  last_printed_at: string | null;
  // R13b (categories): mirrors `ModelSummary.category`/`category_id` above.
  category_id?: number | null;
  category?: CategoryOut | null;
  // R13c: freeform key/value custom fields + a freeform print-tips note.
  metadata: Record<string, string> | null;
  print_tips: string | null;
}

// -- diff ----------------------------------------------------------

export interface DiffEntrySide {
  blob_hash: string;
  size: number;
}

export interface DiffEntry {
  rel_path: string;
  a: DiffEntrySide | null;
  b: DiffEntrySide | null;
}

export interface DiffResponse {
  added: DiffEntry[];
  removed: DiffEntry[];
  changed: DiffEntry[];
  unchanged: DiffEntry[];
}

// -- tags ----------------------------------------------------------

export type TagColor =
  | "slate"
  | "red"
  | "orange"
  | "amber"
  | "green"
  | "teal"
  | "blue"
  | "indigo"
  | "violet"
  | "pink";

/** Compact tag reference embedded in entity payloads (`tag_refs`). `color`
 * is a `#rrggbb` hex string. */
export interface TagRef {
  id: number;
  name: string;
  color?: string | null;
  icon?: string | null;
  description?: string | null;
}

export interface TagCounts {
  models: number;
  model_files: number;
  projects: number;
  attachments: number;
  archives: number;
  collections: number;
  total: number;
}

/** `GET /tags` row; `counts` only with `?with_counts=true`. */
export interface TagOut extends TagRef {
  counts?: TagCounts | null;
}

export interface TagUsage {
  counts: TagCounts;
  models: Array<{ id: number; slug: string; name: string; thumbnail_url: string | null }>;
  projects: Array<{ id: number; name: string; status: string }>;
  collections: Array<{ id: number; title: string; site: string }>;
  archives: Array<{ id: number; name: string | null; result: string; model_id: number | null; has_thumbnail: boolean }>;
}

export interface TagCreate {
  name: string;
  color?: string | null;
  icon?: string | null;
  description?: string | null;
}

export interface TagUpdate {
  name?: string;
  color?: string | null;
  icon?: string | null;
  description?: string | null;
}

// -- categories (R13b, backend/app/schemas/categories.py) ------------------
// Unlike tags (many-per-model), a model has AT MOST ONE category -- a
// coarser, exclusive grouping (mirrors GyroidVault's shelves). `color` is a
// `TagColor` palette name, same fixed 10-key palette tags use -- rendered
// through `tagColorClass`/the same swatch picker pattern as `TagEditor`, not
// a free-form hex string.

export interface CategoryOut {
  id: number;
  name: string;
  color: TagColor | null;
  model_count: number;
}

export interface CategoryCreate {
  name: string;
  color?: TagColor | null;
}

export interface CategoryPatch {
  name?: string;
  color?: TagColor | null;
}

// -- uploads (backend/app/schemas/uploads.py) --------------------------------

export interface UploadResult {
  file_id: number;
  blob_hash: string;
  size: number;
  job_id: string;
}

export interface ExistingUploadModel {
  slug: string;
  name: string;
  url: string;
}

/** ``PUT /uploads`` 409 body: this content already exists elsewhere in the
 * library (R11-C item 18). */
export interface DuplicateUploadOut {
  detail: "duplicate";
  existing: ExistingUploadModel;
  suggested_name: string;
}

// -- jobs (backend/app/schemas/jobs.py) --------------------------------

// `dead` (Task 8): a formal dead-letter state, auto-parked once a job has
// exhausted its `max_attempts` ceiling -- distinct from a plain `failed`
// that's still worth retrying automatically.
export type JobState = "queued" | "running" | "done" | "failed" | "dead";

export interface JobOut {
  id: string;
  celery_id: string | null;
  type: string;
  subject_type: string | null;
  subject_id: number | null;
  state: JobState;
  attempts: number;
  max_attempts: number;
  error: string | null;
  created_at: string;
  updated_at: string;
  /** May retry it. */
  can_edit: boolean;
}

// -- settings / storage config (backend/app/schemas/settings.py, Task 7) --

export type StorageScheme = "local" | "smb" | "s3";

export interface StorageConfigOut {
  backend: StorageScheme;
  config: Record<string, unknown>;
}

export interface StorageConfigIn {
  backend: StorageScheme;
  config: Record<string, unknown>;
}

export interface ConnectionTestOut {
  ok: boolean;
  detail: string;
  latency_ms: number;
}

// -- multi-backend storage CRUD (backend/app/schemas/settings.py, Workstream
// C task C3) -- unlike `StorageConfigIn`/`StorageConfigOut` above (the
// legacy single-backend shim), these operate on a specific
// `storage_backends` row; `config` carries its own `backend` discriminator
// field inside it (same shape `StorageConfigOut.config` already uses since
// both come from the same `redacted()` call server-side).

export interface StorageBackendOut {
  id: number;
  name: string;
  scheme: StorageScheme;
  is_default: boolean;
  config: Record<string, unknown>;
  created_at: string;
  overlaps?: string[];
  /** False when a local folder is missing or an empty mount point; null while a
   * slow drive has not answered yet. */
  connected?: boolean | null;
}

export interface StorageBackendCreateIn {
  name: string;
  config: Record<string, unknown>;
}

export interface StorageBackendUpdateIn {
  name?: string;
  config?: Record<string, unknown>;
}

// -- scan (backend/app/schemas/scan.py, Task 8) ----------------------------

export type ScanState = "queued" | "running" | "done" | "failed" | "skipped";

export interface ScanAdopted {
  model_id: number;
  slug: string;
  revision_id: number;
  files: string[];
}

export interface ScanRelinked {
  file_id: number;
  from: string;
  to: string;
  hash: string;
}

export interface ScanChanged {
  file_id: number;
  storage_path: string;
  old_hash: string;
  new_hash: string;
}

export interface ScanMissing {
  file_id: number;
  storage_path: string;
  model_slug: string;
}

// Added in Task 5's fix wave alongside `verified` -- both must be mirrored
// here even though the earlier Task 5/6 interface note predates them.
export interface ScanError {
  storage_path: string;
  error: string;
}

export interface ScanReport {
  adopted: ScanAdopted[];
  relinked: ScanRelinked[];
  changed: ScanChanged[];
  missing: ScanMissing[];
  errors: ScanError[];
  verified: number;
  /** Why the whole run failed. */
  error?: string;
}

export interface ScanRunOut {
  id: number;
  created_at: string;
  finished_at: string | null;
  state: ScanState;
  files_seen: number;
  files_hashed: number;
  relinked: number;
  adopted: number;
  missing: number;
  report: ScanReport | null;
}

// -- events (SSE, Global Constraints) --------------------------------

export interface JobUpdatedEvent {
  type: "job.updated";
  job_id: string;
  job_type: string;
  state: JobState;
  subject_type: string | null;
  subject_id: number | null;
}

// -- printers/features/events union (backend/app/schemas/printers.py,
// backend/app/api/features.py; M4 Task 8) ----------------------------------

export interface Features {
  printer_enabled: boolean;
  // Round 8 T6: watched-folder slicer auto-import (`app.tasks.slicer_watch`,
  // Round 8 T5). `watch_dir` is the CONTAINER path (or null when
  // unset) -- Settings shows it alongside a note that it maps to
  // `WATCH_HOST_DIR` on the host. `watch_enabled` mirrors
  // the backend's exact beat-entry condition (dir set AND a positive poll
  // interval), so the frontend never re-derives it.
  watch_dir: string | null;
  watch_enabled: boolean;
  // Always true (the virtual printer ships always-on; kept for compat). Its
  // network config lives in Settings -> Server.
  virtual_printer_enabled?: boolean;
  // Slicer enabled + URL set in Settings -> Server (DB only; live health comes
  // from `/settings/server/status` and `/slicer/health`).
  slicer_configured?: boolean;
  // Bambu Studio sidecar enabled + URL set in Settings -> Server.
  orcaslicer_configured?: boolean;
  /** Where the app is reached from outside, without a trailing slash. */
  public_url?: string | null;
  /** ISO 4217 code (`settings/app` currency); "" = no symbol. */
  currency?: string;
}

// `GET`/`PUT /settings/app` (backend/app/schemas/settings.py's
// AppSettingsIn/Out, backend/app/services/app_config.py; Round 10 T1) -- the
// DB-backed runtime config behind `Features` above: the printer toggle and
// the four background-schedule intervals, editable from Settings without an
// env var or restart. All five fields are REQUIRED on `PUT` (full replace,
// nothing secret) -- 0 turns a schedule off.
export interface AppSettings {
  printer_enabled: boolean;
  scan_interval_s: number;
  collection_sync_interval_s: number;
  watch_interval_s: number;
  watch_stable_s: number;
  // R11-B item 14 (print cost estimate): currency-agnostic rates the
  // server prices runs and plate estimates with (PrintEntry.total_cost,
  // PlateOut.est_cost).
  filament_cost_per_kg: number;
  machine_cost_per_hour: number;
  // P8 Task 7: prices a run's logged `energy_kwh` into `energy_cost` --
  // same currency-agnostic convention as the two rates above.
  energy_cost_per_kwh: number;
  energy_price_source: "fixed" | "homeassistant";
  energy_price_ha_entity: string;
  // Library trash: days a trashed model is kept before auto-purge (0 = never).
  trash_retention_days: number;
  // MakerWorld import: keep all print profiles or only those for enabled printers.
  makerworld_profiles: "all" | "owned";
  /** ISO 4217 code costs are formatted with; "" = plain numbers. */
  currency?: string;
}

export interface TrashItem {
  id: number;
  slug: string;
  name: string;
  created_by_user_id: number | null;
  deleted_at: string;
  deleted_by: string | null;
  purge_at: string | null;
  file_count: number;
  size_bytes: number;
}

export interface TrashRevision {
  id: number;
  model_id: number;
  model_slug: string;
  model_name: string;
  /** The model's creator. */
  created_by_user_id: number | null;
  number: number;
  name: string | null;
  deleted_at: string;
  deleted_by: string | null;
  purge_at: string | null;
  size_bytes: number;
}

export interface TrashList {
  items: TrashItem[];
  revisions?: TrashRevision[];
  retention_days: number;
}

export interface TrashCount {
  count: number;
}

// `GET /api/stats` (backend/app/schemas/stats.py, R11-B item 13): cheap
// dashboard aggregates, cached server-side for 30s -- polling this is fine.
export interface StatsOut {
  models: { total: number; favorites: number; archived: number; drafts: number };
  files: {
    total: number;
    bytes_total: number;
    bytes_by_backend: Record<string, number>;
    by_format: Record<string, number>;
  };
  tags: number;
  collections: number;
  prints: {
    total: number;
    succeeded: number;
    failed: number;
    filament_g_total: number;
    duration_s_total: number;
  };
  recent: { models_added_7d: number; prints_7d: number };
  jobs: { running: number; queued: number; failed_24h: number };
  recent_models: ModelSummary[];
  recent_prints: PrintEntry[];
  material_usage: { material_id: number | null; name: string; grams: number; prints: number }[];
}

// -- filament usage stats (backend/app/schemas/stats.py, P5 Task 8) --------

export interface FilamentPointOut {
  t: string;
  grams: number;
  cost: number;
}

export interface FilamentSeriesOut {
  key: string;
  name: string;
  color_hex: string | null;
  total_g: number;
  total_cost: number;
  points: FilamentPointOut[];
}

export interface FilamentStatsOut {
  by_material: FilamentSeriesOut[];
  by_spool: FilamentSeriesOut[];
}

export type PrinterKind = "bambu_lan";

export interface PrinterOut {
  id: number;
  name: string;
  kind: PrinterKind;
  host: string;
  serial: string;
  model: string | null;
  enabled: boolean;
  options: Record<string, unknown>;
  access_code_set: boolean;
  power_off_when_drained?: boolean;
  wear_cost_per_hour?: number | null;
  build_volume_mm: { x: number; y: number; z: number } | null;
  // Q1: model capability table + lifetime print hours (optional: older payloads omit them).
  capabilities?: PrinterCapabilities;
  total_print_hours?: number | null;
  maintenance_mode?: boolean;
  /** Last nozzle diameter (mm) seen from the printer. */
  nozzle_mm?: number | null;
  /** Canonical model key (aliases resolved), null when unknown. */
  model_key?: string | null;
}

export interface PrinterCapabilities {
  model_key?: string | null;
  chamber_heater: boolean;
  chamber_temp: boolean;
  airduct: boolean;
  door: boolean;
  dual_nozzle: boolean;
  aux_fan: boolean;
  chamber_fan: boolean;
  camera: string;
  lidar: boolean;
  max_bed?: number | null;
  max_nozzle?: number | null;
  ams_drying: boolean;
  verified: boolean;
  /** T3: xcam modules this model reports (print-option rows). */
  xcam_modules?: string[];
  sd_browser?: boolean;
  sd_print?: boolean;
  /** T1: drying can only be started from the printer screen (P1P/P1S). */
  drying_screen_only?: boolean;
  /** T1: drying may start while a print runs. */
  ams_drying_while_printing?: boolean;
  /** T2: K-profile (pressure advance) management. */
  kprofiles?: boolean;
}

export interface PrinterCreate {
  name: string;
  kind?: PrinterKind;
  host: string;
  serial: string;
  access_code: string;
  model?: string | null;
  enabled?: boolean;
  options?: Record<string, unknown>;
  build_volume_mm?: { x: number; y: number; z: number } | null;
}

export interface PrinterUpdate {
  name?: string;
  host?: string;
  serial?: string;
  access_code?: string;
  model?: string | null;
  enabled?: boolean;
  power_off_when_drained?: boolean;
  wear_cost_per_hour?: number | null;
  options?: Record<string, unknown>;
  build_volume_mm?: { x: number; y: number; z: number } | null;
}

export interface ProbeOut {
  ok: boolean;
  detail: string;
  gcode_state: string | null;
}

// `POST /printers/detect-serial` (Round 8 T1): reads the serial straight off
// the printer's TLS certificate -- no DB row or access code involved, so the
// "Detect" button works before a printer is even saved.
export interface DetectSerialIn {
  host: string;
  port?: number;
}

export interface DetectSerialOut {
  serial: string | null;
  detail: string;
}

// One AMS filament slot, loaded or empty (M8 G3 + P5 spool tray plan):
// `color` is `#RRGGBB` (alpha stripped) or null for an empty/unknown slot.
// `slot` is the global tray id (unchanged); `ams_unit`/`tray` are the
// per-unit id/tray-within-unit; `tray_uuid` is the RFID tag read off a
// spool (null if empty/untagged). `spool` is filled in once Task 6 ships.
export interface AmsTray {
  slot: number;
  ams_unit: number | null;
  tray: number | null;
  color: string | null;
  material: string | null;
  tray_type: string | null;
  tray_uuid: string | null;
  remain_pct: number | null;
  spool: SpoolBrief | null;
  /** T2: active pressure-advance profile index (-1 / null = default). */
  cali_idx?: number | null;
  k_value?: number | null;
  tray_info_idx?: string | null;
}

export interface SpoolBrief {
  id: number;
  material_type: string;
  brand: string | null;
  color_hex: string | null;
  color_name: string | null;
  low_stock: boolean;
}

// `/api/spools` (P5 spool tray plan, Task 9): physical spool inventory,
// their current AMS slot (if any) and usage ledger. Mirrors
// `backend/app/schemas/inventory.py` 1:1.
export interface SpoolSlot {
  printer_id: number;
  ams_unit: number;
  slot: number;
}

export interface SpoolOut {
  id: number;
  material_id: number | null;
  material_type: string;
  brand: string | null;
  color_hex: string | null;
  color_name: string | null;
  label_weight_g: number;
  empty_weight_g: number | null;
  weight_used_g: number;
  cost_per_kg: number | null;
  location: string | null;
  location_id?: number | null;
  suppliers?: SpoolSupplierLink[];
  low_stock_g: number;
  tray_uuid: string | null;
  tray_info_idx?: string | null;
  orca_preset?: string | null;
  nozzle_temp_min?: number | null;
  nozzle_temp_max?: number | null;
  spoolman_id?: number | null;
  archived_at: string | null;
  last_used_at: string | null;
  last_dried_at?: string | null;
  last_dried_temp_c?: number | null;
  last_dried_hours?: number | null;
  created_by_user_id: number | null;
  created_at: string;
  remaining_g: number;
  low_stock: boolean;
  slot: SpoolSlot | null;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

export interface SpoolCreate {
  material_id?: number | null;
  material_type: string;
  brand?: string | null;
  color_hex?: string | null;
  color_name?: string | null;
  label_weight_g?: number;
  empty_weight_g?: number | null;
  weight_used_g?: number;
  cost_per_kg?: number | null;
  location_id?: number | null;
  low_stock_g?: number;
  tray_uuid?: string | null;
  tray_info_idx?: string | null;
  orca_preset?: string | null;
  nozzle_temp_min?: number | null;
  nozzle_temp_max?: number | null;
}

export interface SpoolUpdate {
  material_id?: number | null;
  material_type?: string;
  brand?: string | null;
  color_hex?: string | null;
  color_name?: string | null;
  label_weight_g?: number;
  empty_weight_g?: number | null;
  weight_used_g?: number;
  cost_per_kg?: number | null;
  location_id?: number | null;
  low_stock_g?: number;
  tray_uuid?: string | null;
  tray_info_idx?: string | null;
  orca_preset?: string | null;
  nozzle_temp_min?: number | null;
  nozzle_temp_max?: number | null;
  archived?: boolean;
  last_dried_at?: string | null;
  last_dried_temp_c?: number | null;
  last_dried_hours?: number | null;
}

export interface SpoolUsageRow {
  id: number;
  print_job_id: number | null;
  archive_id: number | null;
  model_name: string | null;
  grams: number;
  source: string;
  created_at: string;
}

export interface SpoolSeriesPoint {
  t: string;
  remaining_g: number;
}

export interface SpoolDetailOut extends SpoolOut {
  usage: SpoolUsageRow[];
  series: SpoolSeriesPoint[];
}

export interface ManualUsageIn {
  grams: number;
}

export interface SlotAssignIn {
  spool_id: number | null;
}

export interface PrinterStatusPrintJob {
  print_job_id: number;
  file_id: number | null;
  model_id: number | null;
  model_name: string | null;
  revision_id: number | null;
  plate: number | null;
  started_at: string | null;
}

export interface PrinterStatusOut {
  /** Live nozzle diameter (mm); null offline / not reported. */
  nozzle_mm?: number | null;
  /** T1: firmware-aware capabilities (preferred over `PrinterOut.capabilities` when present). */
  capabilities?: PrinterCapabilities | null;
  online: boolean;
  gcode_state: string | null;
  mc_percent: number | null;
  layer_num: number | null;
  total_layer_num: number | null;
  mc_remaining_time: number | null;
  print_error: number | null;
  nozzle_temper: number | null;
  bed_temper: number | null;
  subtask_name: string | null;
  wifi_signal: number | null; // dBm
  trays: AmsTray[];
  // Q1 status schema v2 -- all optional (fan values are percent).
  nozzle_target?: number | null;
  bed_target?: number | null;
  chamber_temper?: number | null;
  chamber_target?: number | null;
  fan_part_pct?: number | null;
  fan_aux_pct?: number | null;
  fan_chamber_pct?: number | null;
  light_on?: boolean | null;
  speed_level?: number | null;
  stage?: string | null;
  hms?: Array<{ attr: number; code: number }>;
  sdcard?: boolean | null;
  nozzle_type?: string | null;
  firmware?: {
    ota: string | null;
    ams: Array<{ id: number; sw_ver: string | null; name?: string | null; product_name?: string | null }>;
  } | null;
  ams_units?: AmsUnit[];
  ext_tray?: AmsTray | null;
  /** Loaded tray (AMS `tray_now`): global slot id, 254 = external spool, 255 = none. */
  tray_now?: number | null;
  /** Enclosure door; only reported for models with a door sensor. */
  door_open?: boolean | null;
  /** Changes when the active job's plate image changes; null without one. */
  print_thumbnail_key?: string | null;
  /** The tray feeding the nozzle (`tray_now` resolved); null when none. */
  active_tray?: AmsTray | null;
  /** The in-flight print job; null when idle. */
  print_job?: PrinterStatusPrintJob | null;
  ipcam?: boolean | null;
  dev_mode?: boolean | null;
  dev_mode_reason?: string | null;
  last_report_at?: string | null;
  awaiting_plate_clear?: boolean;
  /** Printer reports FAILED and nobody confirmed the plate since: the queue will not send. */
  failed_unacknowledged?: boolean;
  /** Slicer-inserted pause ahead; `eta_s` null while the time is unknown. */
  next_pause?: { layer: number; eta_s: number | null } | null;
  print_options?: PrintOptions | null;
  /** Dual nozzle (H2D): per-nozzle state; empty on single-nozzle printers. */
  extruders?: ExtruderState[];
  /** Active extruder: 0 = right, 1 = left. */
  active_extruder?: number | null;
  /** AMS unit id -> feeding extruder (0 = right, 1 = left). */
  ams_extruder_map?: Record<string, number>;
}

export interface ExtruderState {
  id: number;
  side: "right" | "left";
  temp: number | null;
  target: number | null;
  heating: boolean;
  diameter: number | null;
  type: string | null;
}

export interface AmsFeatures {
  humidity: boolean;
  temperature: boolean;
  drying: boolean;
}

export interface AmsUnit {
  id: number;
  /** "ams" | "ams_lite" | "ams_2_pro" | "ams_ht"; null when unknown. */
  type?: string | null;
  /** Display name ("AMS Lite"). */
  model?: string | null;
  slots?: number | null;
  /** Sensorless units (AMS Lite) report humidity/temperature/drying as false. */
  features?: AmsFeatures | null;
  label?: string | null;
  humidity: number | null;
  temp: number | null;
  serial: string | null;
  fw: string | null;
  dry_time_min?: number | null;
  /** 0 off, 1 checking, 2 drying, 3 cooling, 4 stopping, 5 error. */
  dry_status?: number | null;
  dry_sub_status?: number | null;
  dry_sf_reason?: number[];
  humidity_index?: number | null;
  dry_target_temp?: number | null;
  dry_filament?: string | null;
  dry_started_at?: number | null;
}

export interface DevModeWarning {
  printer_id: number;
  name: string;
  reason: string | null;
}

export interface PrintableObject {
  id: number;
  name: string;
  plate: number;
}

export interface ActiveObjectsOut {
  job_id: number | null;
  plate: number | null;
  objects: PrintableObject[];
}

// `POST /printers/{id}/camera/token` (P4 camera plan, Task 4/8): relative
// stream/snapshot URLs carrying a scoped camera token in the query string.
// Cached client-side under its own `["camera-url", id]` key, separate from
// the `["printers"]` prefix the overview/status SSE invalidations touch.
export interface CameraUrlsOut {
  stream_url: string;
  snapshot_url: string;
  expires_at: string;
}

export interface CameraStatusOut {
  status: string;
  source: "a1" | "rtsp" | "external" | "none";
  beta: boolean;
  rotation: number;
  default_fps?: number;
}

export interface OverlayTokenOut {
  id: number;
  printer_id: number;
  label: string | null;
  created_at: string;
  revoked_at: string | null;
}

export interface OverlayTokenCreatedOut extends OverlayTokenOut {
  token: string;
  overlay_url: string;
}

export interface OverlayOut {
  printer_name: string;
  gcode_state: string | null;
  progress: number | null;
  layer: number | null;
  total_layers: number | null;
  remaining_min: number | null;
  nozzle_temp: number | null;
  bed_temp: number | null;
  subtask_name: string | null;
  rotation: number;
  stream_url: string;
  snapshot_url: string;
}

export type PrintJobState =
  | "queued"
  | "uploading"
  | "starting"
  | "printing"
  | "paused"
  | "finished"
  | "failed"
  | "canceled";

export interface PrintJobOut {
  id: number;
  printer_id: number | null;
  printer_name?: string | null;
  file_id: number | null;
  origin: PrintJobOrigin;
  subtask_name: string | null;
  state: PrintJobState;
  progress_pct: number | null;
  remaining_min: number | null;
  layer: number | null;
  total_layers: number | null;
  printer_error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

// -- print plan / send (backend/app/schemas/print_flow.py, P5 Task 7) ------

export type PlanFilamentStatus = "ok" | "color" | "type" | "none";

export interface PlanIn {
  file_id: number;
  plate?: number | null;
  printer_id?: number | null;
  overrides?: Record<number, number>;
}

export interface PlanFilament {
  filament_id: number;
  type: string | null;
  color: string | null;
  grams: number | null;
  tray: number | null;
  status: PlanFilamentStatus;
  delta_e: number | null;
  spool: SpoolBrief | null;
}

export interface PlanPrinter {
  id: number;
  name: string;
  model: string | null;
  idle: boolean;
  compatible: boolean;
  reason: string | null;
}

export interface PlanOptions {
  bed_levelling: boolean;
  flow_cali: boolean;
  timelapse: boolean;
}

export interface PlanOut {
  file_id: number;
  model_id: number | null;
  plate: number | null;
  plates: PlateOut[];
  printer_id: number | null;
  printers: PlanPrinter[];
  filaments: PlanFilament[];
  ams_mapping: number[];
  use_ams: boolean;
  est_duration_s: number | null;
  est_grams: number | null;
  est_cost: number | null;
  warnings: string[];
  /** `plate_not_cleared` | `printer_failed`: a direct send needs `plate_cleared`. */
  hold?: string | null;
  options: PlanOptions;
}

export interface PrintRequest {
  /** Confirms the plate is empty (needs printer control access). */
  plate_cleared?: boolean;
  file_id: number;
  plate?: number;
  subtask_name?: string | null;
  use_ams?: boolean;
  ams_mapping?: number[];
  bed_levelling?: boolean;
  flow_cali?: boolean;
  timelapse?: boolean;
}

export interface SendIn extends PrintRequest {
  printer_id: number;
}

export interface PrintJobUpdatedEvent {
  type: "print_job.updated";
  print_job_id: number;
  printer_id: number;
  state: PrintJobState;
}

/** `slice.updated`: a queue entry's slice (`queue_id`) or a standalone slice
 * job (`slice_job_id`) changed state. */
export interface SliceUpdatedEvent {
  type: "slice.updated";
  state: string;
  slice_job_id: string | null;
  queue_id: number | null;
  file_id: number | null;
  sliced_file_id: number | null;
}

/** `orcaslicer.file_returned`: a file was saved back from OrcaSlicer into the model. */
export interface OrcaSlicerFileReturnedEvent {
  type: "orcaslicer.file_returned";
  model_slug: string;
  model_id: number;
  file_id: number;
  name: string;
  sliced: boolean;
  /** Set when the file is a print sent to the review inbox rather than a save. */
  source?: "print";
}

/** `orcaslicer.session_started`: an OrcaSlicer session was opened (possibly from another tab). */
export interface OrcaSlicerSessionStartedEvent {
  type: "orcaslicer.session_started";
  token: string;
  model_slug: string;
  file_name: string;
}

/** `orcaslicer.session_updated`: files were added to the active OrcaSlicer session. */
export interface OrcaSlicerSessionUpdatedEvent {
  type: "orcaslicer.session_updated";
  token: string;
  model_slug: string;
}

/** `orcaslicer.printers_changed`: a printer was added/renamed/removed or its loaded filaments changed. */
export interface OrcaSlicerPrintersChangedEvent {
  type: "orcaslicer.printers_changed";
}

/** A round hole of a placed part, assembly coordinates, mm. */
export interface AssemblyHole {
  component: string;
  placement: number;
  /** Centre of the mouth. */
  at: GuideVector;
  /** Out of the mouth. */
  axis: GuideVector;
  d: number;
  depth: number;
  /** Listed from both ends. */
  through: boolean;
  countersunk?: boolean;
}
export interface AssemblyHolesPage {
  holes: AssemblyHole[];
  /** Components still being searched; event `assembly.holes` follows. */
  pending: string[];
  failed: string[];
  /** Components whose search stopped early: there may be more holes. */
  incomplete: string[];
  next_cursor: string | null;
}

/** Holes of a part of this version's assembly were found. */
export interface AssemblyHolesEvent {
  type: "assembly.holes";
  revision_id: number;
}

export type AppEvent =
  | JobUpdatedEvent
  | PrintJobUpdatedEvent
  | SliceUpdatedEvent
  | OrcaSlicerFileReturnedEvent
  | OrcaSlicerSessionStartedEvent
  | OrcaSlicerSessionUpdatedEvent
  | OrcaSlicerPrintersChangedEvent
  | GuideProgressEvent
  | GuideWarningsEvent
  | GuideCommentsEvent
  | HardwareUpdatedEvent
  | HardwareImportUpdatedEvent
  | AssemblyHolesEvent
  | HardwareStockEvent
  | GuideBuildEvent
  | QueueUpdatedEvent
  | PlatePartsReadEvent;

/** One's own build of a model changed (another device). */
export interface GuideBuildEvent {
  type: "guide_build.updated";
  model_id: number;
  user_id: number;
}

/** Queue entries of these models were added, changed or removed. */
export interface QueueUpdatedEvent {
  type: "queue.updated";
  model_ids: number[];
}

/** The plates of a model's older sliced files have been read. */
export interface PlatePartsReadEvent {
  type: "plate_parts.read";
  model_id: number;
}

/** A comment on a guide was added, changed or removed. */
export interface GuideCommentsEvent {
  type: "guide.comments_changed";
  revision_id: number;
  /** Open comments on the whole version's guide, its steps' included. */
  open_comments: number;
  /** The comment's step; null for one on the guide itself. */
  step_id: string | null;
  step_open_comments: number | null;
}

/** Catalogue entries were added, changed or deleted. */
export interface HardwareUpdatedEvent {
  type: "hardware.updated";
  ids: number[];
}

/** A hardware pack import moved on (`user_id`: whose it is). */
export interface HardwareImportUpdatedEvent {
  type: "hardware_import.updated";
  id: number;
  user_id: number;
  state: HardwareImportState | "deleted";
  done: number;
  total: number | null;
}

/** A guide's warnings were counted again. */
export interface GuideWarningsEvent {
  type: "guide.warnings_counted";
  revision_id: number;
}

/** The signed-in user's own guide ticks changed (another device). */
export interface GuideProgressEvent {
  type: "guide_progress.updated";
  revision_id: number;
  user_id: number;
}

// -- imports (backend/app/schemas/imports.py, app/models/enums.py) --------

export type ImportSite = "thingiverse" | "printables" | "makerworld";
export type ImportState = "pending" | "fetching" | "downloading" | "done" | "failed";

export interface ImportOut {
  id: number;
  url: string;
  site: ImportSite;
  external_id: string | null;
  state: ImportState;
  model_id: number | null;
  error: string | null;
  meta: Record<string, unknown> | null;
  /** Set when the user dismissed this failed import (stops counting in the nav badge). */
  dismissed_at: string | null;
  /** Who started it, or followed the synced collection; null is admin-only. */
  created_by_user_id: number | null;
  /** Present on list rows whose import produced a model (for linking). */
  model_slug?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ImportPage {
  items: ImportOut[];
  next_cursor: string | null;
}

export interface ImportCreate {
  url: string;
  /** Followed (local) collection to file the model under once imported. */
  collection_id?: number | null;
  /** Tag names applied once the import completes. */
  tags?: string[];
  /** Per-import override of the `makerworld_profiles` setting. */
  profile_filter?: "all" | "owned";
}

export interface ImportTokensIn {
  thingiverse_token: string;
  makerworld_token: string;
}

// "***" when set, "" otherwise
export interface ImportTokensOut {
  thingiverse_token: string;
  makerworld_token: string;
}

// Imports reuse the existing `job.updated` shape (JobUpdatedEvent above) --
// no new event type; only useEvents.tsx's handler gains an
// `import_from_url` branch.

// `GET /imports/search` (Workstream B task B1) -- browse-then-import search
// results for a single site.
export interface SearchResult {
  site: ImportSite;
  external_id: string;
  title: string;
  url: string;
  author: string | null;
  thumbnail_url: string | null;
}

// Per-site outcome of a federated `GET /imports/search` (M8 E1): counts,
// whether another page likely exists, and errors, so the UI can label each
// site and surface which upstream failed or needs a token.
export interface SiteSearchStatus {
  site: ImportSite;
  count: number;
  has_more: boolean;
  status: "ok" | "error";
  detail: string | null;
}

export interface SearchResponse {
  results: SearchResult[];
  per_site: SiteSearchStatus[];
}

// -- followed collections + review queue (M8 H) ----------------------------

export type CollectionSyncMode = "auto" | "review";

/** One of the signed-in user's lists on a site (`GET /imports/lists`). */
export interface RemoteList {
  site: ImportSite;
  list_id: string;
  kind: string;
  title: string;
  count: number | null;
}

export interface FollowedCollection {
  id: number;
  site: ImportSite;
  list_id: string;
  kind: string;
  title: string;
  mode: CollectionSyncMode;
  last_synced_at: string | null;
  last_error: string | null;
  created_at: string;
  /** Up to 4 member-model thumbnail URLs for the card's 2x2 collage. */
  preview_thumbnails: string[];
  tag_refs?: TagRef[];
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

/** An item a `review`-mode sync found but didn't import. */
export interface PendingImport {
  id: number;
  collection_id: number;
  site: ImportSite;
  external_id: string;
  title: string;
  url: string;
  thumbnail_url: string | null;
  created_at: string;
  // R7 T1: the collection this item should be GROUPED/DISPLAYED under,
  // resolved server-side from real membership (often more specific than the
  // stamped `collection_id` above -- see `PendingImportOut` in
  // backend/app/schemas/collections.py).
  group_collection_id: number;
  group_title: string;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

// -- Bambu Lab account (backend/app/schemas/settings.py, Workstream B task
// B2) -- connecting an account powers MakerWorld's authenticated search +
// file downloads; anonymous MakerWorld access only sees trending results
// and can't download files (see backend/app/services/bambu_auth.py).
// NEITHER request nor response type below ever carries a token.

export type BambuRegion = "global" | "china";

export interface BambuStatusOut {
  connected: boolean;
  account: string | null;
  region: BambuRegion;
  // True iff connected AND the stored refresh token's last refresh attempt
  // failed (import-health task) -- the expiry-banner UX signal so the
  // frontend can tell "not configured" apart from "configured but the
  // session died" (backend/app/schemas/settings.py's BambuStatusOut).
  needs_reconnect: boolean;
}

export interface BambuLoginIn {
  account: string;
  password: string;
  region: BambuRegion;
}

export interface BambuVerifyIn {
  account: string;
  code: string;
  region: BambuRegion;
  mfa_context: Record<string, unknown>;
}

// Shared by both /settings/bambu/login and /settings/bambu/verify --
// `status` is "connected" or "mfa_required"; `mfa_context` is the opaque
// continuation to echo back into a follow-up verify call when MFA is
// required (never a secret value itself).
export interface BambuLoginOut {
  status: "connected" | "mfa_required";
  account: string | null;
  region: BambuRegion | null;
  mfa_context: Record<string, unknown> | null;
}

// -- Printables account (backend/app/schemas/settings.py, Workstream A task
// A1) -- connecting an account is what makes the Saved tab's Printables
// collections/likes sync possible (see backend/app/services/
// printables_auth.py). Printables has no login flow this app can drive
// itself, so "connect" is pasting the browser's `auth.refresh_token` cookie
// value. NEITHER request nor response type below ever carries a token.

export interface PrintablesStatusOut {
  connected: boolean;
  username: string | null;
  user_id: string | null;
}

export interface PrintablesConnectIn {
  refresh_token: string;
}

// -- browser-extension API tokens (backend/app/schemas/settings.py, M10
// Workstream A) -- session-gated mint/list/revoke of the SEPARATE
// bearer-token auth plane the sideloaded extension uses. `ApiTokenMintOut`
// is the ONE place the plaintext token is ever present in a response;
// `ApiTokenOut` (the list shape) never carries the token or its hash.

export interface ApiTokenCreateIn {
  label: string;
}

export interface ApiTokenMintOut {
  id: number;
  label: string;
  token: string;
  created_at: string;
}

export interface ApiTokenOut {
  id: number;
  label: string;
  created_at: string;
  last_used_at: string | null;
  user_id: number;
  username: string;
}

// -- print history (backend/app/schemas/prints.py, Branch 5 Task 1) --------
// A user-entered log of print attempts, distinct from the print queue's
// worklist (`QueueEntry` below) and `print_jobs`' live send-to-printer
// telemetry (M4, `PrintJobOut` above).

export type PrintResult = "success" | "fail" | "partial";

// -- materials (R13c) -------------------------------------------------------
// Filament profiles a print can reference (`PrintEntry.material_id`), in
// addition to the freeform `filament` text note.

// Known kind values offered by the material form's `Select` (backend's
// `MaterialCreate`/`MaterialUpdate`/`MaterialOut.kind` are a plain
// `str | None`, not DB/pydantic-enforced against this list -- it's a
// client-side convenience list, not the wire type).
export type MaterialKind = "PLA" | "PETG" | "ABS" | "ASA" | "TPU" | "Resin" | "Other";

export interface MaterialOut {
  id: number;
  name: string;
  kind: string | null;
  color: string | null;
  vendor: string | null;
  notes: string | null;
  print_count: number;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

export interface MaterialCreate {
  name: string;
  kind?: string | null;
  color?: string | null;
  vendor?: string | null;
  notes?: string | null;
}

export interface MaterialPatch {
  name?: string;
  kind?: string | null;
  color?: string | null;
  vendor?: string | null;
  notes?: string | null;
}

// The nested `material` a `PrintEntry` carries (`backend/app/schemas/
// prints.py`'s `PrintMaterialOut`) -- a smaller shape than `MaterialOut`
// (no `vendor`/`notes`/`print_count`).
export interface PrintMaterialOut {
  id: number;
  name: string;
  kind: string | null;
  color: string | null;
}

export type PrintJobOrigin = "app" | "external";
export type ArchiveResult = "completed" | "failed" | "canceled" | "stopped";
export type FetchState = "pending" | "done" | "missing" | "error";
export type PrintQuality = "good" | "reject";
export type PrintSource = "manual" | "printer" | "external";

/** One per-tray estimated filament row on an archived run. */
export interface EstFilament {
  /** Slicer filament index. */
  slot?: number | null;
  /** Mapped AMS tray, when the job carried an ams_mapping. */
  tray?: number | null;
  type?: string | null;
  color?: string | null;
  grams?: number | null;
  [key: string]: unknown;
}

export interface PrintEntry {
  id: number;
  model_id: number | null;
  print_job_id: number | null;
  source: PrintSource;
  quality: PrintQuality | null;
  failure_reason: string | null;
  filament_cost: number | null;
  machine_cost: number | null;
  energy_kwh: number | null;
  energy_cost: number | null;
  wear_cost: number | null;
  total_cost: number | null;
  created_by_user_id: number | null;
  printed_at: string;
  printer_name: string | null;
  printer_deleted?: boolean;
  filament: string | null;
  filament_g: number | null;
  result: PrintResult;
  duration_min: number | null;
  notes: string | null;
  created_at: string;
  // R13c: optional structured material reference alongside the freeform
  // `filament` text fallback (mirrors backend `PrintMaterialOut`).
  material_id: number | null;
  material: PrintMaterialOut | null;
  // R13c: populated only by `GET /stats`'s `recent_prints` (backend's
  // `PrintOut.model_slug`/`model_name`) -- `null` for every other caller
  // (per-model listing already scopes to one model).
  model_slug: string | null;
  model_name: string | null;
}

// `POST /models/{model_id}/prints` payload -- an omitted `printed_at` lets
// the server default to now (its own `server_default=now()`), and an
// omitted `result` defaults to `"success"` server-side.
export interface PrintCreateIn {
  printed_at?: string;
  printer_name?: string | null;
  material_id?: number | null;
  filament?: string | null;
  filament_g?: number | null;
  result?: PrintResult;
  duration_min?: number | null;
  notes?: string | null;
}

// `PATCH /prints/{print_id}` payload -- all fields optional; only the ones
// present are applied (backend's `exclude_unset` patch semantics, same as
// `NotePatch`/`ModelPatch`).
export interface PrintPatchIn {
  printed_at?: string;
  printer_name?: string | null;
  material_id?: number | null;
  filament?: string | null;
  filament_g?: number | null;
  result?: PrintResult;
  duration_min?: number | null;
  notes?: string | null;
  quality?: PrintQuality | null;
  failure_reason?: string | null;
}

// -- print archive (backend/app/schemas/archives.py, P2) -------------------

export interface ArchiveLatestRun {
  id: number;
  outcome: ArchiveResult;
  finished_at: string | null;
  duration_s: number | null;
  total_cost: number | null;
}

export interface ArchiveRun {
  id: number;
  archive_id: number;
  print_job_id: number | null;
  printer_id: number | null;
  printer_name: string | null;
  started_at: string | null;
  finished_at: string | null;
  printed_at: string;
  outcome: PrintResult;
  duration_min: number | null;
  filament_g: number | null;
  filament_cost: number | null;
  machine_cost: number | null;
  wear_cost: number | null;
  energy_cost: number | null;
  total_cost: number | null;
  is_latest: boolean;
}

export interface ArchiveOut {
  id: number;
  tag_refs?: TagRef[];
  print_job_id: number;
  printer_id: number | null;
  printer_name: string;
  origin: PrintJobOrigin;
  subtask_name: string | null;
  model_id: number | null;
  model_slug: string | null;
  model_name: string | null;
  revision_id: number | null;
  result: ArchiveResult;
  duration_s: number | null;
  est_filament: EstFilament[] | null;
  plate: number | null;
  fetch_state: FetchState;
  fetch_error: string | null;
  has_thumbnail: boolean;
  has_file: boolean;
  has_snapshot: boolean;
  has_timelapse: boolean;
  media_note: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  created_by_user_id: number | null;
  run: PrintEntry | null;
  // W5 archive runs: a reprint of the same file+plate appends a run.
  run_count?: number;
  latest_run?: ArchiveLatestRun | null;
  // T7 archive extras (optional so older fixtures still type-check)
  recorded_result?: ArchiveResult;
  result_override?: ArchiveResult | null;
  notes?: string | null;
  tags?: string[];
  confirm_requested?: boolean;
  confirm_expires_at?: string | null;
  user_verdict?: ArchiveVerdict | null;
  user_verdict_source?: VerdictSource | null;
  verdict_at?: string | null;
  verdict_by_user_id?: number | null;
  photos?: ArchivePhoto[];
  // Source attachments (source project / Fusion F3D)
  has_source?: boolean;
  source_name?: string | null;
  source_linked?: boolean;
  has_f3d?: boolean;
  f3d_name?: string | null;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

// -- print queue (backend/app/schemas/queue.py, Branch 4 Task 1) -----------
// An ordered "models to print" worklist. `position` is a dense 1-based rank
// over the whole queue, renumbered on every insert/delete/reorder.

export type QueueState =
  | "waiting"
  | "slicing"
  | "ready"
  | "dispatched"
  | "held"
  | "failed"
  | "done"
  | "skipped";

export interface QueueEntry {
  id: number;
  model_id: number;
  position: number;
  /** A member may only trade places between their own entries with the same value;
   * null: not ready to run, so it can't move past anyone. */
  swap_group?: string | null;
  added_at: string;
  model: ModelSummary;
  // Round 8 Task 3: the newest sliced `.gcode.3mf` file on the model's
  // current revision, if any -- lets the queue row offer a "Print" action
  // directly. `null` when the model has no current revision, or none of its
  // current-revision files are a sendable gcode_3mf yet.
  printable_file: FileOut | null;
  // P6 Task 6/9: per-file dispatch columns (`backend/app/schemas/queue.py`'s
  // `QueueEntryOut`) -- `printer_id` is the requested target (`null` =
  // "any printer"/unassigned lane), `assigned_printer_id` is set once the
  // dispatcher claims the row (state `dispatched` and later).
  printer_id?: number | null;
  recipe_id?: number | null;
  recipe_name?: string | null;
  file_id?: number | null;
  sliced_file_id?: number | null;
  plate?: number | null;
  copies?: number;
  state?: QueueState;
  assigned_printer_id?: number | null;
  print_job_id?: number | null;
  attempts?: number;
  last_error?: string | null;
  // Tail of the slicer CLI output from the last failed slice.
  last_log?: string | null;
  // Time/grams/plates of `sliced_file_id` once its metadata is extracted.
  sliced_meta?: SlicedMeta | null;
  file_name?: string | null;
  // P7 review/billing plan (`backend/app/schemas/queue.py`'s
  // `QueueEntryOut`): review gate + billing columns.
  cost_center_id?: number | null;
  review_state?: ReviewState;
  reviewed_by?: number | null;
  reviewed_at?: string | null;
  review_note?: string | null;
  reserved_cost?: number | null;
  hold_reason?: string | null;
  // P8 Task 7: this entry's printer target is being held off by a firing
  // HA alert link (`hold_queue=true`) -- distinct from `hold_reason` above
  // (the review/billing hold), both can be set independently.
  printer_hold_reason?: string | null;
  // M6: who queued it, for the review inbox.
  created_by?: { id: number; username: string } | null;
  /** "orcaslicer" when sent from OrcaSlicer's Print button. */
  source?: "orcaslicer" | null;
  /** Filament slots the print uses (1-based, for display). */
  slots?: { slot: number; color: string | null; material: string | null }[];
  // T4 scheduling (see `QueueSchedulingFields` below).
  scheduled_at?: string | null;
  manual_start?: boolean;
  require_previous_success?: boolean;
  auto_off_after?: boolean;
  preheat_override?: PreheatOverride | null;
  preheat_chamber_target?: number | null;
  batch_id?: number | null;
  released_at?: string | null;
  stage?: QueueStage | null;
  waiting_reason?: string | null;
  skipped_reason?: string | null;
  batch?: { id: number; name: string } | null;
  // Queue-card details: required filament slots with the spool mapped onto
  // each, a colour-mismatch flag, and the up-front cost estimate.
  filaments?: QueueFilament[];
  colour_mismatch?: boolean;
  estimated_cost?: number | null;
  /** How the slice was configured (null for an as-sliced entry). */
  slice_options?: { base?: SettingsBaseKind | null; overrides?: SettingOverrides | null } | null;
  /** Settings read back from the sliced output's project_settings. */
  effective?: Record<string, unknown> | null;
  /** Override keys whose effective value differs from what was intended. */
  override_mismatch?: string[];
}

export interface QueueFilament {
  slot: number;
  type: string | null;
  color: string | null;
  grams: number | null;
  tray: number | null;
  spool_id: number | null;
  spool_name: string | null;
  spool_color: string | null;
  colour_mismatch: boolean;
}

export interface RepriceResult {
  candidates: number;
  repriced: number;
  delta: number;
  dry_run: boolean;
}

export type SettingsBaseKind = "file" | "recipe";

/** Curated per-setting overrides (backend allowlist); absent key = not overridden. */
export interface SettingOverrides {
  layer_height?: number;
  /** "40%" */
  sparse_infill_density?: string;
  sparse_infill_pattern?: string;
  wall_loops?: number;
  top_shell_layers?: number;
  bottom_shell_layers?: number;
  enable_support?: boolean;
  support_type?: string;
  brim_type?: string;
  /** file filament slot -> slicer filament profile id. */
  filament_profile_ids?: Record<string, number>;
}


export interface QueueEnqueueBody extends QueueSchedulingFields {
  model_id?: number | null;
  file_id?: number | null;
  plate?: number | null;
  printer_id?: number | null;
  recipe_id?: number | null;
  copies?: number;
  ams_mapping?: number[] | null;
  options?: PlanOptions | null;
  front?: boolean;
  cost_center_id?: number | null;
  /** Queue a recipe slice even when the part does not fit the printer bed. */
  force?: boolean;
  /** What the slice starts from: the file's own settings, or the recipe's. */
  base?: SettingsBaseKind;
  /** Per-setting overrides on top of the base. */
  overrides?: SettingOverrides | null;
}

// -- review gate (backend/app/models/enums.py `ReviewState`, P7 review/
// billing plan) ------------------------------------------------------------

export type ReviewState = "none" | "pending" | "approved" | "rejected";

export interface ReviewIn {
  action: "approve" | "reject";
  note?: string | null;
}

export interface ReviewCountOut {
  count: number;
}

// -- finance (backend/app/schemas/finance.py, P7 review/billing plan Task
// 5): billing config, cost centers, ledger, deposits/adjustments. Money is
// always a plain JSON number at 2dp -- never a string. -------------------

export type LedgerKind = "deposit" | "adjustment" | "charge" | "reservation" | "release";

export interface FinanceConfig {
  billing_enabled: boolean;
}

export interface CostCenter {
  id: number;
  name: string;
  owner_user_id: number | null;
  group_id: number | null;
  budget_total: number | null;
  budget_monthly: number | null;
  balance: number;
  open_reserved: number;
  month_spent: number;
  available: number | null;
  active: boolean;
}

export interface CostCenterCreateIn {
  name: string;
  owner_user_id?: number | null;
  group_id?: number | null;
  budget_total?: number | null;
  budget_monthly?: number | null;
}

export interface CostCenterPatchIn {
  name?: string;
  budget_total?: number | null;
  budget_monthly?: number | null;
  active?: boolean;
}

export interface LedgerEntry {
  id: number;
  cost_center_id: number;
  kind: LedgerKind;
  amount: number;
  print_queue_id: number | null;
  print_id: number | null;
  created_by_user_id: number | null;
  created_by_username?: string | null;
  note: string | null;
  created_at: string;
}

export interface DepositIn {
  cost_center_id: number;
  amount: number;
  kind?: LedgerKind;
  note?: string | null;
}

// -- printers overview (backend/app/schemas/printers.py, P3 Task 1) --------
// One-call dashboard payload: every visible printer's live status + active
// job + recent history, plus the queue's head and cross-printer recent runs.

/** A `PrintJobOut` resolved onto its file's model. All three fields are
 * `null` when the job has no `file_id` (an `external` job) or the file's
 * revision/model was since deleted. */
export interface ActiveJobOut extends PrintJobOut {
  plate: number | null;
  model_id: number | null;
  model_slug: string | null;
  model_name: string | null;
  /** Plate thumbnail of the job's stored 3MF, else null. */
  thumbnail_url?: string | null;
  /** Up-front cost estimate of the queue item that started this job. */
  estimated_cost?: number | null;
}

export interface PrinterOverviewItem {
  printer: PrinterOut;
  status: PrinterStatusOut;
  active_job: ActiveJobOut | null;
  last_runs: ArchiveOut[];
  can_print: boolean;
  can_control: boolean;
  // P6 Task 8: up to 3 non-terminal queue entries targeting THIS printer
  // (`printer_id == id` or, once dispatched, `assigned_printer_id == id`).
  up_next: QueueEntry[];
  // P8 Task 7: this printer's currently-firing HA alert, if any, and
  // whether that alert is ALSO holding the dispatcher off this printer
  // (`hold_queue=true` on the firing link) -- distinct from merely being
  // reported.
  ha_alert?: string | null;
  ha_held?: boolean;
  plate_check_stalled?: boolean;
}

export interface PrintersOverviewOut {
  printers: PrinterOverviewItem[];
  up_next: QueueEntry[];
  recent_runs: ArchiveOut[];
}

// -- duplicate-files report (backend/app/schemas/reports.py, Branch 4 Task 1)
// Files sharing a blob hash across more than one model -- reclaimable
// storage from the same content having been imported/uploaded more than once.

export interface DuplicateFile {
  model_id: number;
  model_slug: string;
  model_name: string;
  model_archived: boolean;
  file_id: number;
  file_name: string;
  // Round 11 T4: whether this copy lives on its model's CURRENT revision --
  // a copy on a superseded revision can't be deleted (file ops are
  // current-revision-only, same guard as `DELETE /files/{id}`), so the
  // duplicates page excludes it from keeper/deletable choices.
  is_current_revision: boolean;
}

export interface DuplicateGroup {
  blob_hash: string;
  size: number;
  wasted_bytes: number;
  files: DuplicateFile[];
}

export interface DuplicatesReport {
  groups: DuplicateGroup[];
  total_wasted_bytes: number;
}

// `POST /reports/duplicates/resolve` (Round 11 T2): the client picks a
// "keeper" file per duplicate group and the server deletes every other copy
// in that group.

export interface KeepChoice {
  blob_hash: string;
  file_id: number;
}

/** Why a copy the request named wasn't deleted (backend
 * `try_delete_duplicate_copy` + `resolve_duplicates`). A union, not a bare
 * string, mirroring `SkipReason` in backend/app/schemas/reports.py: the page
 * treats these differently (an old-revision skip was never promised, so it
 * doesn't warrant a warning toast), and a renamed reason should break the
 * build rather than quietly slip past that check. */
export type SkipReason = "not_found" | "not_current_revision" | "store_pending" | "keeper_missing";

export interface SkippedCopy {
  file_id: number;
  reason: SkipReason;
}

export interface DuplicatesResolveOut {
  deleted: number;
  reclaimed_bytes: number;
  skipped: SkippedCopy[];
}

// -- storage tree browser (R13b, `GET /storage/tree?path=`) ----------------
// Plain-file-browser navigation over the raw storage layout: `dirs` are the
// immediate subdirectories of `path` (each with its own file/model counts),
// `files` are the raw files that live directly under `path`, and `model` is
// non-null when `path` is itself a single model's own directory (its
// summary, for the header strip above the file list).

export interface StorageTreeDir {
  name: string;
  path: string;
  file_count: number;
  model_count: number;
}

export interface StorageTreeFile {
  id: number;
  name: string;
  rel_path: string;
  size: number;
  kind: BlobKind;
  format: BlobFormat;
  model_slug: string;
  blob_hash: string;
  revision_id: number;
}

export interface StorageTreeOut {
  path: string;
  dirs: StorageTreeDir[];
  files: StorageTreeFile[];
  /** Total files directly in this folder (the `files` list is paged). */
  total_files?: number;
  model: ModelSummary | null;
}

// --- P1 admin (users, groups, OIDC providers) ---

export type UserRole = "admin" | "member" | "viewer";

export interface GroupRef {
  id: number;
  name: string;
}

export interface UserAdminOut {
  id: number;
  username: string;
  display_name: string | null;
  email: string | null;
  role: UserRole;
  is_active: boolean;
  has_password: boolean;
  oidc_linked: boolean;
  last_login_at: string | null;
  groups: GroupRef[];
}

export interface UserCreateIn {
  username: string;
  password?: string | null;
  display_name?: string | null;
  email?: string | null;
  role?: UserRole;
}

export interface UserPatchIn {
  display_name?: string | null;
  email?: string | null;
  role?: UserRole;
  is_active?: boolean;
}

export interface PrinterAccessIO {
  printer_id: number;
  can_print: boolean;
  can_control: boolean;
  requires_review: boolean;
}

export interface GroupMemberOut {
  user_id: number;
  username: string;
  source: string;
}

export interface GroupOut {
  id: number;
  name: string;
  description: string | null;
  permissions: string[];
  members: GroupMemberOut[];
  printer_access: PrinterAccessIO[];
}

export interface GroupCreateIn {
  name: string;
  description?: string | null;
  permissions?: string[];
}

export interface GroupPatchIn {
  name?: string;
  description?: string | null;
  permissions?: string[];
}

export interface OidcProviderOut {
  id: number;
  name: string;
  slug: string;
  discovery_url: string;
  client_id: string;
  has_client_secret: boolean;
  scopes: string;
  groups_claim: string;
  group_mapping: Record<string, number>;
  admin_group: string | null;
  auto_create_users: boolean;
  link_by_email: boolean;
  enabled: boolean;
  trusts_idp_mfa: boolean;
  /** Server-computed; display as-is, never rebuild from window.location. */
  callback_url: string;
}

export interface OidcProviderCreateIn {
  name: string;
  slug: string;
  discovery_url: string;
  client_id: string;
  client_secret: string;
  scopes?: string;
  groups_claim?: string;
  group_mapping?: Record<string, number>;
  admin_group?: string | null;
  auto_create_users?: boolean;
  link_by_email?: boolean;
  enabled?: boolean;
  trusts_idp_mfa?: boolean;
}

export type OidcProviderPatchIn = Partial<OidcProviderCreateIn>;

// -- slicer profiles, recipes and sidecar health (backend/app/schemas/
// slicing.py, P6 "slicer, profiles and dispatch" plan) -------------------

export type ProfileKind = "printer" | "process" | "filament";
export type ProfileSource = "import" | "builtin" | "synced";
export type Fanout = "single" | "spread" | "first_n";

export interface ProfileCompat {
  model_key: string;
  nozzle_mm: number | null;
}

export type NozzleSource = "override" | "live" | "last_seen" | "assumed";

/** `GET /profiles` envelope. */
export interface ProfileListOut {
  items: SlicerProfile[];
  /** Rows matching kind/q before scope filtering ("N of M"). */
  total: number;
  nozzle_source: NozzleSource | null;
  nozzle_mm?: number | null;
}

export interface SlicerProfile {
  /** From the newest history entry. */
  changed_by?: string | null;
  changed_by_ai?: boolean;
  id: number;
  name: string;
  kind: ProfileKind;
  printer_model: string | null;
  nozzle_mm: number | null;
  source: ProfileSource;
  cloud_source?: "orca" | "bambu" | null;
  /** System-derived scope metadata (read-only). */
  printer_model_key?: string | null;
  compat?: ProfileCompat[] | null;
  layer_height_mm?: number | null;
  /** Set only when listed with `?printer_id=`. */
  in_scope?: boolean | null;
  scope_reason?: string | null;
  /** Names the selected printer's model (+ nozzle) explicitly. */
  preferred?: boolean | null;
  /** `?dedup=1`: this user copy replaced a stock preset of the same name. */
  overrides_stock?: boolean | null;
  created_by_user_id: number | null;
  created_at: string;
  updated_at: string;
  // Only present on `GET /profiles/{id}` or `GET /profiles?full=1`.
  data?: Record<string, unknown> | null;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

// -- profile editor (E1): resolved settings, compare ------------------------

export type SettingValue = string | number | boolean | (string | number | boolean)[];

export interface ProfileSetting {
  value: SettingValue;
  parent_value: SettingValue | null;
  inherited: boolean;
  changed: boolean;
  tab: string;
  group: string;
}

export interface ProfileSectionCount {
  tab: string;
  group: string;
  total: number;
  changed: number;
}

export interface ProfileSectionMap {
  tab: string;
  group: string;
  keys: string[];
}

export interface ProfileSettings {
  /** From the newest history entry. */
  changed_by?: string | null;
  changed_by_ai?: boolean;
  id: number;
  name: string;
  kind: ProfileKind;
  source: ProfileSource;
  /** System/vendor presets: edits are rejected (409); use save-as. */
  read_only: boolean;
  inherits: string | null;
  parent: { id: number; name: string } | null;
  changed_count: number;
  section_counts: ProfileSectionCount[];
  sections: ProfileSectionMap[];
  settings: Record<string, ProfileSetting>;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

/** `compatible_printers: []` means "all printers" and is a real override. */
export interface ProfileSettingsPatch {
  set?: Record<string, SettingValue>;
  reset?: string[];
}

export interface ProfileSaveAsIn extends ProfileSettingsPatch {
  name: string;
}

export interface ProfileCompareRow {
  key: string;
  tab: string;
  group: string;
  /** Profile id (string key in JSON) -> resolved value; null when absent. */
  values: Record<string, SettingValue | null>;
  all_equal: boolean;
}

export interface ProfileCompare {
  kind: ProfileKind;
  profiles: { id: number; name: string }[];
  rows: ProfileCompareRow[];
}

export interface ProfileImportResult {
  created: number;
  updated: number;
  /** Rows a sidecar sync left alone because they're imported or user-edited. */
  skipped?: number;
  /** Names skipped because they are someone else's (counted in `skipped`). */
  not_owner?: string[];
}

export interface PrintRecipe {
  /** From the newest history entry. */
  changed_by?: string | null;
  changed_by_ai?: boolean;
  id: number;
  name: string;
  printer_profile_id: number;
  process_profile_id: number;
  filament_profile_ids: (number | null)[];
  bed_type: string;
  options: Record<string, unknown>;
  target_printer_id: number | null;
  target_printer_model: string | null;
  fanout: Fanout;
  n: number | null;
  created_by_user_id: number | null;
  created_at: string;
  /** The process profile this recipe slices with (replaces the file's own settings). */
  process_profile_name?: string | null;
  process_layer_height_mm?: number | null;
  /** The recipe's printer profile (compared with the machine a 3MF was made for). */
  printer_profile_name?: string | null;
  printer_nozzle_mm?: number | null;
  /** Only set when listed with `?printer_id=`; null/absent otherwise. */
  compatible?: boolean | null;
  incompatible_reason?: string | null;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}

export interface PrintRecipeIn {
  name: string;
  printer_profile_id: number;
  process_profile_id: number;
  filament_profile_ids?: (number | null)[];
  bed_type: string;
  options?: Record<string, unknown>;
  target_printer_id?: number | null;
  target_printer_model?: string | null;
  fanout?: Fanout;
  n?: number | null;
}

export interface SlicerHealth {
  configured: boolean;
  ok: boolean;
  version?: string | null;
  error?: string | null;
  busy?: boolean | null;
  running?: number | null;
  max_concurrency?: number | null;
  job_timeout_s?: number | null;
  mem_limit?: number | null;
  slicer_version?: string | null;
}

export interface SlicedMeta {
  print_time_s: number | null;
  filament_g: number | null;
  plate_count: number | null;
  plates: { index: number; prediction_s: number | null; weight_g: number | null }[];
  file_name: string | null;
}

export type SliceJobState = "queued" | "running" | "done" | "failed" | "cancelled";

/** `GET /slice-jobs/{id}` (backend `SliceJobOut`). */
export interface SliceJob {
  id: string;
  file_id: number;
  model_id: number | null;
  model_slug: string | null;
  file_name: string | null;
  recipe_id: number | null;
  pipeline_id?: number | null;
  plate: number | null;
  state: SliceJobState;
  error: string | null;
  log_tail: string | null;
  sliced_file_id: number | null;
  meta: {
    print_time_s: number | null;
    filament_g: number | null;
    plate_count: number | null;
    plates: { index: number; prediction_s: number | null; weight_g: number | null }[];
  } | null;
  created_at: string;
  updated_at: string;
}

// -- Home Assistant settings (backend/app/schemas/home_assistant.py, P8
// Task 7) -- connection config (secrets write-only, "***" sentinel
// convention), the two connection tests, and `ha_links` CRUD. -----------

export type HaRole = "energy_kwh" | "power_w" | "door" | "smoke" | "temp" | "humidity";

export type HaConditionOp = "eq" | "ne" | "gt" | "gte" | "lt" | "lte" | "in";

export interface HaCondition {
  op: HaConditionOp;
  value: string | number | (string | number)[];
}

export interface HaBridgeStatus {
  connected: boolean;
  error: string | null;
  actor_ok?: boolean;
  actor_error?: string | null;
  at: number;
}

export interface HaSettings {
  ha_mqtt_url: string | null;
  ha_mqtt_user: string | null;
  has_mqtt_password: boolean;
  ha_discovery_prefix: string;
  ha_url: string | null;
  has_token: boolean;
  ha_actor_user_id: number | null;
  ha_actor_username: string | null;
  actor_ok: boolean;
  actor_error: string | null;
  pull_status: { ok: boolean; errors?: string[]; checked_at?: string; [key: string]: unknown } | null;
  bridge_status: HaBridgeStatus | null;
}

// All fields optional (sentinel-merge): omitted keeps, for a secret field
// "" clears and anything else (re)sets it. Also reused, unsaved, as the
// override body for the two connection-test endpoints.
export interface HaSettingsIn {
  ha_mqtt_url?: string | null;
  ha_mqtt_user?: string | null;
  ha_mqtt_password?: string | null;
  ha_discovery_prefix?: string | null;
  ha_url?: string | null;
  ha_token?: string | null;
  ha_actor_user_id?: number | null;
}

export interface HaActor {
  id: number;
  username: string;
}

export interface HaTestOut {
  ok: boolean;
  detail: string;
}

export interface HaLink {
  id: number;
  printer_id: number | null;
  printer_name: string | null;
  entity_id: string;
  role: HaRole;
  alert_condition: HaCondition | null;
  hold_queue: boolean;
  pause_print: boolean;
  created_by_user_id: number | null;
  created_at: string;
  updated_at: string;
  /** power_w links: false when a higher-priority source feeds the printer. */
  active: boolean;
  shadowed_by: { kind: "energy_link" | "plug"; name: string | null } | null;
}

export interface HaLinkIn {
  printer_id?: number | null;
  entity_id: string;
  role: HaRole;
  alert_condition?: HaCondition | null;
  hold_queue?: boolean;
  pause_print?: boolean;
}

export type HaLinkPatchIn = Partial<HaLinkIn>;

// `/api/virtual-printers` (backend/app/schemas/virtual_printers.py, Q11).
export type VirtualPrinterMode = "queue" | "review" | "archive" | "proxy";

export interface VirtualPrinter {
  id: number;
  name: string;
  model: string;
  serial: string;
  access_code: string;
  mode: VirtualPrinterMode;
  target_printer_id: number | null;
  enabled: boolean;
  created_by_user_id: number | null;
  created_at: string;
  updated_at: string;
}

export interface VirtualPrinterIn {
  name: string;
  model: string;
  mode: VirtualPrinterMode;
  target_printer_id?: number | null;
  enabled?: boolean;
}

export interface VirtualPrinterPatchIn extends Partial<VirtualPrinterIn> {
  regenerate_access_code?: boolean;
}

// Q5 (`/printers/{id}/hms|firmware|diagnostic`, `/printers/discover`).
export interface HmsFault {
  code: string;
  full_code: string;
  kind: "hms" | "print_error";
  severity: string;
  severity_level: number;
  module: string;
  description: string | null;
  wiki_url: string;
  actions: string[];
}

export interface FirmwareInfo {
  model_supported: boolean;
  current: string | null;
  latest: string | null;
  release_notes: string | null;
  release_time: string | null;
  checked_at: string | null;
  download_available: boolean;
  update_available: boolean;
  upload: { status?: string; version?: string } | null;
}

export interface DiagnosticCheck {
  id: string;
  status: "ok" | "fail" | "skip";
  hint: string;
  detail: string | null;
}

export interface DiagnosticReport {
  ok: boolean;
  checks: DiagnosticCheck[];
}

export interface DiagnosticIn {
  host: string;
  serial: string;
  access_code: string;
  model?: string | null;
}

export interface DiscoveredPrinter {
  host: string;
  serial: string;
  model_hint: string | null;
  source: "ssdp" | "sweep";
}

// --- Q7: maintenance, smart plugs, backups, updates ---
export type MaintenanceStatus = "ok" | "soon" | "overdue";
export interface MaintenanceTask {
  id: number;
  printer_id: number;
  name: string;
  interval_hours: number | null;
  interval_days: number | null;
  last_done_at: string | null;
  notes: string | null;
  status: MaintenanceStatus;
  hours_since: number | null;
  days_since: number | null;
  hours_remaining: number | null;
  days_remaining: number | null;
}
export interface MaintenanceTaskIn {
  name: string;
  interval_hours?: number | null;
  interval_days?: number | null;
  notes?: string | null;
}
export interface MaintenanceLog {
  id: number;
  task_id: number;
  done_at: string;
  hours_at: number | null;
  note: string | null;
  created_by_user_id: number | null;
}
export type PlugKind = "tasmota" | "ha" | "mqtt" | "rest";
export type PlugDelayMode = "time" | "temperature";
export interface PlugIn {
  name: string;
  printer_id: number | null;
  controls_printer_power: boolean;
  kind: PlugKind;
  config: Record<string, unknown>;
  auto_off: boolean;
  auto_off_after_min: number | null;
  off_delay_mode: PlugDelayMode;
  off_temp_threshold: number;
  auto_on_before_print: boolean;
  auto_off_after_drying: boolean;
  drying_off_delay_min: number;
  power_alert_enabled: boolean;
  power_alert_high_w: number | null;
  power_alert_low_w: number | null;
  schedule_enabled: boolean;
  schedule_on_time: string | null;
  schedule_off_time: string | null;
  schedule_tz: string;
  show_in_switchbar: boolean;
}
export interface PlugOut extends PlugIn {
  /** Left behind by a printer delete; controlling it needs settings:write until re-linked. */
  orphaned?: boolean;
  id: number;
  energy_kwh: number;
  last_state: string | null;
  last_power_w: number | null;
  last_polled_at: string | null;
  last_error: string | null;
}
export interface BackupRun {
  id: number;
  kind: string;
  status: string;
  size_bytes: number | null;
  location: string | null;
  git_pushed: boolean;
  /** Pushed, but the database dump was too large and only settings went. */
  git_dump_skipped?: boolean;
  error: string | null;
  created_by_user_id: number | null;
  created_at: string;
  finished_at: string | null;
}
export type GitProvider = "github" | "gitlab" | "gitea" | "forgejo";
export interface OpsSettings {
  backup_enabled: boolean;
  backup_interval_hours: number;
  backup_retention: number;
  git_provider: GitProvider | null;
  git_base_url: string | null;
  git_repo: string | null;
  git_branch: string;
  git_token_set: boolean;
  git_push_dump?: boolean;
  update_check_enabled: boolean;
}
export type OpsSettingsIn = Partial<Omit<OpsSettings, "git_token_set">> & { git_token?: string };
export interface UpdateInfo {
  latest: string | null;
  current: string;
  url: string | null;
  notes: string | null;
  update_available: boolean;
  checked_at: string | null;
  error: string | null;
  checking?: boolean;
}

// ---- T7 archive extras ----

export type ArchiveVerdict = "good" | "bad";
export type VerdictSource = "dialog" | "link" | "plate_clear" | "card" | "api";

export interface ArchivePhoto {
  filename: string;
  kind: "photo" | "timelapse";
  uploaded_by: number | null;
  at: string;
}

export interface ArchivePatchIn {
  notes?: string | null;
  tags?: string[];
  result_override?: ArchiveResult | null;
  /** Link (number) or unlink (null) the archive's library model. */
  model_id?: number | null;
  revision_id?: number | null;
}

export interface CompareOut {
  archives: ArchiveOut[];
  settings_diff: { key: string; values: Record<string, unknown> }[];
  filament: Record<string, EstFilament[] | null>;
  time: Record<string, { estimated_s: number | null; actual_s: number | null }>;
  correlation: { key: string; value: unknown; success_rate: number; n: number }[];
}

export interface CalendarDay {
  date: string;
  count: number;
  ok: number;
  failed: number;
  hours: number;
}

export interface ArchivePurgeSettings {
  enabled: boolean;
  older_than_days: number;
  keep_failed: boolean;
  keep_with_verdict: boolean;
}
export interface PurgePreview {
  count: number;
  bytes: number;
}
export interface PurgeRunOut {
  deleted: number;
  bytes: number;
}
export interface LeftoverBlobs {
  count: number;
  ready: number;
  recent: number;
  last_run_at: string | null;
  last_deleted: number;
  last_bytes: number;
  error?: string | null;
}
export interface LeftoverCleanupOut {
  deleted: number;
  bytes: number;
  skipped: number;
}
export interface PurgeStats {
  last_run_at: string | null;
  last_deleted: number;
  last_bytes: number;
  next_run: string | null;
}

export interface ConfirmSettings {
  enabled: boolean;
  external_prints: boolean;
  default_outcome: ArchiveVerdict | null;
  default_after_h: number;
  default_good_on_plate_clear: boolean;
}

export interface TimelapseInfo {
  duration_s: number;
  fps: number;
  width: number;
  height: number;
  bytes: number;
  frames?: number | null;
  layers?: number | null;
}
export interface TimelapseProcessIn {
  trim_start: number;
  trim_end?: number;
  speed: number;
  save_mode: "replace" | "new";
}
export interface TimelapseJobState {
  state: "pending" | "running" | "done" | "error";
  error: string | null;
  filename: string | null;
}

// ---- T4 queue scheduling ----
// backend/app/schemas/queue.py + api/batches.py (docs/superpowers/plans/2026-10-24-t4-be.md).

export type PreheatOverride = "on" | "off";
export type QueueStage = "preheating" | "soaking";

/** Writable scheduling fields shared by enqueue, PATCH /queue/{id} and batches.
 * `null` clears on PATCH; omitted keys are left untouched. */
export interface QueueSchedulingFields {
  scheduled_at?: string | null;
  manual_start?: boolean;
  require_previous_success?: boolean;
  auto_off_after?: boolean;
  preheat_override?: PreheatOverride | null;
  preheat_chamber_target?: number | null;
  /** Enqueue only. */
  batch_id?: number | null;
}

/** `POST /queue/plates`: one entry per plate in a batch; `printer_id` null = any printer. */
export interface QueueEnqueuePlatesBody extends Omit<QueueSchedulingFields, "batch_id"> {
  file_id: number;
  plates: number[];
  printer_id?: number | null;
  recipe_id?: number | null;
  copies?: number;
  ams_mapping?: number[] | null;
  /** plate number -> AMS mapping for that plate. */
  plate_ams_mappings?: Record<string, number[]> | null;
  options?: PlanOptions | null;
  cost_center_id?: number | null;
  force?: boolean;
  base?: SettingsBaseKind;
  overrides?: SettingOverrides | null;
  name?: string;
  /** Add the plate entries to this existing batch. */
  batch_id?: number | null;
}

export type BatchStatus = "draft" | "active" | "done" | "cancelled";

export interface BatchProgress {
  total: number;
  done: number;
  failed: number;
  skipped: number;
  waiting: number;
}

export interface Batch {
  id: number;
  name: string;
  model_id: number | null;
  file_id: number | null;
  model_name?: string | null;
  file_name?: string | null;
  ams_mapping?: number[] | null;
  options?: PlanOptions | null;
  copies_per_entry?: number;
  recipe_id: number | null;
  printer_id: number | null;
  quantity: number;
  status: BatchStatus;
  due_date: string | null;
  notes: string;
  plate_targets: Record<string, number>;
  cost_center_id: number | null;
  created_by_user_id: number | null;
  created_at: string;
  progress: BatchProgress;
}

export interface BatchIn extends Omit<QueueSchedulingFields, "batch_id"> {
  name: string;
  model_id?: number | null;
  file_id?: number | null;
  recipe_id?: number | null;
  base?: SettingsBaseKind;
  overrides?: SettingOverrides | null;
  printer_id?: number | null;
  quantity: number;
  due_date?: string | null;
  notes?: string;
  plate_targets?: Record<string, number>;
  cost_center_id?: number | null;
  ams_mapping?: number[] | null;
  options?: PlanOptions | null;
  copies_per_entry?: number;
}

/** PATCH /batches/{id}: no scheduling fields; quantity/plate_targets/recipe_id/
 * printer_id only while the batch is a draft. */
export type BatchPatch = Partial<
  Pick<BatchIn, "name" | "quantity" | "due_date" | "notes" | "plate_targets" | "recipe_id" | "printer_id">
>;

export interface QueueSettings {
  require_plate_clear: boolean;
  pause_heads_up_min: number;
}

export interface QueuePreheatSettings {
  enabled: boolean;
  chamber_targets: Record<string, number>;
  bed_targets: Record<string, number>;
  max_wait_s: number;
  soak_s: number;
  keep_warm_enabled: boolean;
  keep_warm_bed_c: number;
  keep_warm_max_min: number;
}

// ---- T5 spool housekeeping ----
export interface Supplier {
  id: number;
  name: string;
  website: string | null;
  customer_number: string | null;
  note: string | null;
  created_at: string;
  spool_count?: number;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}
export interface SupplierIn {
  name: string;
  website?: string | null;
  customer_number?: string | null;
  note?: string | null;
}

export interface SpoolSupplierLink {
  supplier_id: number;
  supplier_name?: string;
  article_number: string | null;
  quoted_price_per_kg: number | null;
  is_purchase_source: boolean;
}

export interface LocationSensor {
  id: number;
  location_id: number;
  name: string;
  entity_id: string;
  kind: string;
  device_class: string | null;
  unit: string | null;
  alert_above: number | null;
  alert_below: number | null;
  notify_on_alert: boolean;
  show_on_card: boolean;
  sort_order: number;
  last_state: string | null;
  last_changed_at: string | null;
  alerting: boolean;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}
export type SensorKind = "temperature" | "humidity" | "other";
export interface LocationSensorIn {
  name: string;
  entity_id: string;
  kind?: SensorKind;
  alert_above?: number | null;
  alert_below?: number | null;
  notify_on_alert?: boolean;
  show_on_card?: boolean;
  sort_order?: number;
}
export interface HaEntity {
  entity_id: string;
  friendly_name: string | null;
  device_class: string | null;
  unit: string | null;
  state: string | null;
}
export interface SensorReading {
  sensor_id: number;
  name?: string;
  kind?: string;
  entity_id?: string;
  state: string | null;
  unit: string | null;
  alerting: boolean;
  last_changed_at: string | null;
}
export interface StorageLocation {
  id: number;
  name: string;
  identifier: string | null;
  created_at: string;
  spool_count?: number;
  sensors?: LocationSensor[];
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}
export interface StorageLocationIn {
  name: string;
  identifier?: string | null;
}

export interface ColorCatalogEntry {
  id: number;
  manufacturer: string;
  color_name: string;
  hex: string;
  material: string | null;
  is_default: boolean;
  extra_colors: string[] | null;
  effect_type: string | null;
  /** Whether the caller may change this row (ownership and permission). */
  can_edit?: boolean;
  created_by_username?: string | null;
}
export interface ColorCatalogIn {
  manufacturer: string;
  color_name: string;
  hex: string;
  material?: string | null;
  extra_colors?: string[];
  effect_type?: string | null;
}

export interface BulkSpoolUpdate {
  material_type?: string;
  brand?: string | null;
  color_hex?: string | null;
  color_name?: string | null;
  location_id?: number | null;
  cost_per_kg?: number | null;
  low_stock_g?: number;
  label_weight_g?: number;
  last_dried_at?: string | null;
}
export interface BulkResult {
  /** `code: "not_owner"`: skipped because it belongs to someone else. */
  results: Array<{ id: number; ok: boolean; error?: string | null; code?: "not_owner" | null }>;
  not_found: number[];
}

export interface CsvImportRow {
  line: number;
  action: "create" | "update" | "error" | "skipped";
  spool_id?: number | null;
  errors: string[];
  warnings: string[];
}
export interface CsvImportPreview {
  token: string | null;
  rows: CsvImportRow[];
  summary: { create: number; update: number; error: number; skipped?: number };
  warnings?: string[];
}
export interface CsvImportResult {
  created: number;
  updated: number;
  errors: number;
  /** Rows left alone because they belong to someone else. */
  skipped?: number;
}

export type LabelTemplate = "tight" | "roomy";
export type LabelPage = "a4" | "letter" | "roll_62mm";
export type LabelFormat = "pdf" | "png";
export type LabelField = "name" | "material" | "swatch" | "weight" | "qr" | "number";
export const LABEL_FIELDS: LabelField[] = ["name", "material", "swatch", "weight", "qr", "number"];
export interface LabelRequest {
  ids: number[];
  template: LabelTemplate;
  page: LabelPage;
  /** Content blocks to print (spool labels only). */
  fields?: LabelField[];
  /** Leading sheet cells to skip (partly used label sheet). */
  offset?: number;
}

// ---- T3 printer ops ----
export type XcamSensitivity = "low" | "medium" | "high" | "never_halt";
export interface XcamState {
  enable: boolean | null;
  /** The printer reports only low|medium|high; `never_halt` is local-only. */
  sensitivity?: XcamSensitivity | null;
}
export interface PrintOptions {
  xcam?: Record<string, XcamState>;
  print_halt?: boolean | null;
  auto_recovery?: boolean | null;
  auto_switch_filament?: boolean | null;
}
export type PrintOptionKey = "auto_recovery" | "auto_switch_filament";

export interface SlotConfigIn {
  tray_info_idx: string;
  tray_type: string;
  sub_brand: string;
  /** RRGGBB[AA] without "#". */
  color: string;
  nozzle_min: number;
  nozzle_max: number;
  apply_device: boolean;
}

export interface RemoteFile {
  name: string;
  /** Full path on the SD card, e.g. "/model/a.3mf". */
  path: string;
  size: number | null;
  mtime: string | null;
  is_dir: boolean;
}
export interface FileStorage {
  total?: number | null;
  used?: number | null;
  free?: number | null;
  source?: string | null;
  present?: boolean | null;
}
export type SlotDeviceStatus = "applied" | "pending" | "skipped" | "failed";
export interface SlotConfigOut {
  trays: unknown[];
  device: { status: SlotDeviceStatus; [k: string]: unknown };
}

// ---- T1 AMS drying ----

export interface DryingStartIn {
  ams_id: number;
  temp: number;
  duration_hours: number;
  filament?: string;
  rotate_tray?: boolean;
}

export type DryingScheduleStatus = "pending" | "waiting" | "running" | "done" | "failed" | "cancelled";

export interface ScheduledDrying {
  id: number;
  printer_id: number;
  ams_id: number;
  temp: number;
  duration_hours: number;
  filament: string;
  rotate_tray: boolean;
  start_after: string | null;
  status: DryingScheduleStatus;
  waiting_reason: string | null;
  error_code: string | null;
  started_at: string | null;
  finished_at: string | null;
  source: "manual" | "ambient" | "queue";
  created_by_user_id: number | null;
  created_at: string;
}

export interface DryingScheduleIn extends DryingStartIn {
  start_after?: string;
}

export interface DryingPreset {
  n3f_temp: number;
  n3s_temp: number;
  n3f_hours: number;
  n3s_hours: number;
}

export interface DryingSettings {
  presets: Record<string, DryingPreset>;
  ams_humidity_good: number;
  ams_humidity_fair: number;
  per_type_thresholds: Record<string, number>;
  ambient_drying_enabled: boolean;
  ambient_sustained_min: number;
  queue_drying_enabled: boolean;
  queue_drying_block: boolean;
  print_drying_enabled: boolean;
}

// ---- T2 K-profiles ----

export interface KProfile {
  cali_idx: number;
  setting_id: string;
  filament_id: string;
  name: string;
  k_value: number;
  n_coef: number;
  extruder_id: number;
  nozzle_id?: string | null;
  nozzle_diameter: string | number;
  ams_id?: number | null;
  tray_id?: number | null;
  note?: string | null;
}

export interface KProfileList {
  profiles: KProfile[];
  nozzle_diameter: string;
  fetched_at?: string | null;
}

/** 202 body: the printer has not answered yet; poll with `request_id`. */
export interface KProfilePending {
  status: "pending";
  /** Absent on a lock-follower 202: re-poll the same URL. */
  request_id?: string;
}

export interface KProfileIn {
  name: string;
  filament_id: string;
  k_value: number;
  n_coef: number;
  nozzle_diameter: string;
  extruder_id: number;
  nozzle_id?: string | null;
  /** Omit to create; send to edit. */
  setting_id?: string;
  cali_idx?: number;
}

export interface KProfileSelectIn {
  ams_id: number;
  tray_id: number;
  cali_idx: number;
  filament_id: string;
  nozzle_diameter: string;
}

export interface SpoolKProfile {
  printer_id: number;
  extruder: number;
  nozzle_diameter: number;
  nozzle_type?: string | null;
  k_value: number;
  n_coef: number | null;
  name: string | null;
  cali_idx: number | null;
  setting_id: string | null;
}

export interface ScheduleField {
  key: string;
  unit: "days" | "hours" | "count";
  min: number;
  max: number;
  value: number;
}
export interface ScheduleJob {
  id: string;
  kind: "daily" | "interval";
  always_on: boolean;
  external: boolean;
  enabled: boolean;
  days: number[];
  time: string;
  every_min: number;
  min_every: number;
  max_every: number;
  fields: ScheduleField[];
  next_run: string | null;
  last_run_at: string | null;
  last_status: string | null;
  last_result: string | null;
  running: boolean;
  /** Invalid stored settings: a deleting job will not run until fixed. */
  error: string | null;
}
export interface ScheduleTimezone {
  timezone: string;
  effective: string;
  server_default: string;
  error?: string | null;
}
export interface SchedulesOut {
  timezone: ScheduleTimezone;
  jobs: ScheduleJob[];
}
export interface ScheduleJobIn {
  enabled?: boolean;
  days?: number[];
  time?: string;
  every_min?: number;
  extra?: Record<string, number>;
}

// Assembly guides and the hardware catalogue. Lengths are mm, Z-up.
export type HardwareCategory =
  | "screw" | "nut" | "washer" | "insert" | "standoff" | "magnet" | "bearing"
  | "threaded_rod" | "pin" | "spring" | "o_ring" | "rivet" | "spacer" | "custom";
interface HardwareFinish {
  material?: string | null;
  finish?: string | null;
}
export type HardwareSpec = HardwareFinish &
  (
    | {
        category: "screw";
        head:
          | "socket" | "button" | "countersunk" | "pan" | "hex" | "set"
          | "cheese" | "low_profile" | "flange" | "button_flange" | "thumb" | "shoulder";
        /** Shoulder screws only. */
        shoulder_diameter?: number | null;
        shoulder_length?: number | null;
        thread: string;
        length: number;
        self_tapping?: boolean;
        drive?: "hex" | "torx" | "phillips" | "slotted" | "pozidriv" | null;
      }
    | { category: "nut"; style: "hex" | "lock" | "square" | "square_thin" | "flange" | "t_slot"; thread: string }
    | { category: "washer"; style: "flat" | "large" | "spring"; thread: string }
    | {
        category: "insert";
        /** Absent: heat-set. */
        style?: "heat_set" | "wood";
        thread: string;
        length: number;
        outside_diameter: number;
      }
    | { category: "threaded_rod"; thread: string; length: number }
    | { category: "pin"; diameter: number; length: number }
    | { category: "spring"; outside_diameter: number; wire: number; length: number; rate?: number | null }
    | { category: "o_ring"; inside_diameter: number; section: number }
    | { category: "rivet"; head: "dome" | "countersunk" | "large"; diameter: number; length: number }
    | { category: "spacer"; inside_diameter: number; outside_diameter: number; length: number }
    | { category: "standoff"; ends: "male_female" | "female_female"; thread: string; length: number }
    | {
        category: "magnet";
        shape: "disc" | "block";
        thickness: number;
        diameter?: number | null;
        length?: number | null;
        width?: number | null;
        grade?: string | null;
      }
    | { category: "bearing"; code: string; bore: number; outside_diameter: number; width: number }
    | {
        category: "custom";
        kind: string;
        label?: string | null;
        /** x, y, z; z out of the hole. Without it there is no shape and no places. */
        size?: GuideVector | null;
        fields?: Record<string, number | string> | null;
      }
  );
/** One number with where it comes from. */
export interface HardwareSize {
  value: number;
  unit: "mm" | "deg";
  from: "standard" | "entry" | "estimate";
  note?: string;
}

export interface HardwareOut {
  /** What it takes to model the joint; what has no source is left out. */
  dimensions?: Record<string, HardwareSize>;
  /** Nominal, without print allowance. */
  holes?: Record<string, HardwareSize>;
  /** Which holes have no sourced size. */
  holes_note?: string | null;
  /** Where z = 0 of its CAD is on the part. */
  seat?: string | null;
  id: number;
  category: HardwareCategory;
  spec: HardwareSpec;
  name: string;
  standard: string | null;
  notes: string | null;
  added_by_ai: boolean;
  /** How to draw it. */
  shape?: HardwareShape;
  /** The file drawn in the shape's place. */
  cad?: HardwareCad | null;
  files: HardwareFile[];
  /** The packs that name it: source and licence. */
  packs: HardwarePackRef[];
  /** Whether the caller may change the entry's files and the entry. */
  can_edit: boolean;
  /** Its makers. */
  sources: HardwareSource[];
  /** Own stock of exactly this entry; only in `GET /api/hardware`. */
  mine?: number;
}

export interface HardwarePackRef {
  name: string;
  title: string | null;
  version: string | null;
  /** Of this maker. */
  source_id: number | null;
  /** Data Package `licenses`, `sources`, `contributors`. */
  licenses: { name?: string; path?: string; title?: string }[] | null;
  sources: { title?: string; path?: string }[] | null;
  contributors: { title?: string }[] | null;
  homepage: string | null;
  /** Columns the app does not know ("More"). */
  extra: Record<string, unknown> | null;
}

// Hardware packs: POST /api/hardware/imports?filename= (raw body) or /from-library {pack},
// poll or listen until `ready`, show the rows, POST {id}/apply.
// Also: PUT {id}/mapping, POST {id}/cancel|resume|undo, DELETE {id}, GET|PUT|DELETE
// /api/hardware/mappings, GET /api/hardware/packs, /export?ids=&files=, /pack-schema, /pack-kinds.
export type HardwareImportState =
  | "reading" | "ready" | "applying" | "undoing" | "done" | "failed" | "cancelled" | "undone";
/** adds: only adds (a maker, empty fields, files). differs: has differences; `adds` of
 *  the row says what else it adds. */
export type HardwareImportRowStatus = "new" | "adds" | "differs" | "same" | "refused";

export interface HardwareImport {
  id: number;
  state: HardwareImportState;
  filename: string;
  pack: {
    name: string;
    title?: string;
    version?: string;
    licenses?: HardwarePackRef["licenses"];
    homepage?: string;
    [more: string]: unknown;
  } | null;
  counts: Record<HardwareImportRowStatus, number>;
  /** Rows the last apply took. */
  picked: number;
  /** Rows an apply writes something for: of the selection in the answer of apply,
   *  else of every row. */
  changes: number;
  /** Rows that would change nothing but your stock. */
  stock_only: number;
  /** Heading: field, told by the values. Apply needs `confirm_guesses` while set. */
  guessed: Record<string, string> | null;
  total: number | null;
  done: number;
  error: string | null;
  notes: string[];
  /** Heading: field, common column, "text", or null (kept). */
  columns: Record<string, string | null> | null;
  /** Heading: up to 3 of its values, as written. */
  samples: Record<string, string[]> | null;
  mapping: HardwareMapping | null;
  /** Kind: rows. */
  kinds: Record<string, number>;
  by_ai: boolean;
  created_at: string;
  /** What runs, or was stopped (cancelled, failed) and resume goes on with. */
  phase: "reading" | "applying" | "undoing" | null;
  /** Rows that have been applied: then the mapping cannot change. */
  applied: number;
  /** Catalogue entries this import added that an undo would try to remove. */
  undoable_parts?: number;
  /** What an undo removed and kept; `kept.entries`/`makers` are listed per row. */
  undo: { removed: HardwareUndoCounts; kept: HardwareUndoCounts } | null;
}

export interface HardwareUndoCounts {
  entries: number;
  makers: number;
  stock: number;
}

export interface HardwareImportRow {
  n: number;
  table: string;
  line: number;
  status: HardwareImportRowStatus;
  /** Why refused, or a note (a file left out). */
  reason: string | null;
  kind: string;
  name: string;
  spec: HardwareSpec | null;
  maker: HardwareSourceIn | null;
  notes: string | null;
  quantity: number | null;
  files: string[];
  /** Of a changed row: "maker", empty fields, file names. */
  adds: string[];
  /** Kept as they are: field: [have, pack]. */
  differences: Record<string, [unknown, unknown]>;
  /** Differences that cannot be taken: why. A row is takable if one is not here. */
  blocked: Record<string, string>;
  /** Changes nothing but your stock; `stock: true` picks it. */
  stocks: boolean;
  /** Differences taken. */
  taken: string[];
  picked: boolean;
  applied: boolean;
  hardware_id: number | null;
  /** Left by an undo; `hardware_id` and `name` are of the entry, for a link. */
  kept: { what: "entry" | "maker"; why: string; hardware_id: number; name: string }[];
}

/** `GET /api/hardware/imports/{id}/entries?status=&kind=&q=&cursor=&limit=`. */
export type HardwareExportFiles = "none" | "cad" | "all";

/** What a search and its filters match, as the list does. */
export interface HardwareExportMatch {
  q?: string;
  category?: HardwareCategory;
  kind?: string;
  thread?: string;
  head?: string;
  length_from?: number;
  length_to?: number;
  mine?: boolean;
}

/** A whole group, under the search and filters it was picked with. */
export interface HardwareExportGroup extends HardwareExportMatch {
  category: HardwareCategory;
  key: string;
}

/** `POST /api/hardware/export`: ids, groups and match together; none: all. */
export interface HardwareExportIn {
  ids?: number[] | null;
  groups?: HardwareExportGroup[];
  match?: HardwareExportMatch;
  exclude?: number[];
  files?: HardwareExportFiles;
}

/** `POST /api/hardware/delete`: as an export's choice, but never "all". */
export type HardwareDeleteIn = Omit<HardwareExportIn, "files">;

export type HardwareKeptWhy = "not_yours" | "in_guide" | "in_stock";

export interface HardwareDeleteOut {
  deleted: number;
  kept: Record<HardwareKeptWhy, number>;
  /** Of a preview, to delete by. */
  digest: string | null;
  /** A preview's page: what goes, then what stays. */
  items: { id: number; name: string; why: HardwareKeptWhy | null }[];
  next: number | null;
  /** Of a preview: parts to go that a project's parts list names. */
  on_parts_lists: number;
}

export interface HardwareExportCount {
  parts: number;
  files: number;
  bytes: number;
  /** Of the files, those that came from another site. */
  sourced: number;
}

/** `GET /api/hardware/groups`: parts of one kind and size. */
export interface HardwareGroup {
  category: HardwareCategory;
  kind: string | null;
  /** The kind as kinds are compared. */
  kind_key?: string | null;
  key: string;
  variant: string | null;
  size: string | null;
  count: number;
  /** Its parts, when all groups' fit one page. */
  ids?: number[] | null;
}

export interface HardwareGroupPage {
  groups: HardwareGroup[];
  total: number;
  next_cursor: string | null;
  threads: string[];
  /** Every kind, with how many match the search. */
  kinds?: HardwareKindCount[];
  suggested: HardwareSuggestion[];
  understood: Record<string, unknown> | null;
}

export interface HardwareImportRowPage {
  items: HardwareImportRow[];
  total: number;
  next_cursor: number | null;
}

/** `POST {id}/apply`; `{}` takes every row not refused. */
export interface HardwareImportSelect {
  rows?: number[] | null;
  exclude?: number[];
  status?: HardwareImportRowStatus[] | null;
  kind?: string | null;
  q?: string | null;
  /** `rows[].n` picked besides what the filters and `exclude` say. */
  include?: number[];
  /** Rows whose differences to take (also picked). */
  take?: number[];
  /** Take the differences of every picked row. */
  take_all?: boolean;
  /** The guessed columns are right (else 409 `confirm_guesses`). */
  confirm_guesses?: boolean;
  /** Write nothing: the answer says `picked` and `changes`. */
  dry_run?: boolean;
  /** Take quantity as own stock where there is none yet; picks `stocks` rows too,
   *  whatever `status`/`kind`/`q`/`rows` say, but not excluded ones. */
  stock?: boolean;
}

export interface HardwareMapping {
  columns?: Record<string, string | null>;
  /** Same in every row, such as `kind` or `head`. */
  set?: Record<string, string>;
  /** Heading: the unit of its numbers, over the one the heading says. */
  units?: Record<string, "mm" | "cm" | "m" | "in" | "ft">;
}

export interface HardwareSavedMapping {
  id: number;
  name: string;
  mapping: HardwareMapping;
}

export interface HardwareLibrary {
  /** False: no library address is set (Server settings). */
  enabled: boolean;
  packs: {
    name: string;
    title: string | null;
    version: string | null;
    parts: number | null;
    bytes: number | null;
    license: string | null;
    /** Version applied here. */
    installed: string | null;
  }[];
}

/** One maker's version of a catalogue entry. */
export interface HardwareSource {
  id: number;
  /** May be empty. */
  brand: string;
  part_number: string | null;
  hole_mm: number | null;
  url: string | null;
  notes: string | null;
  created_by_user_id: number | null;
  /** Its own file, drawn where a guide names it. */
  cad?: HardwareCad | null;
}

/** `POST|PATCH /api/hardware/{id}/sources[/{source_id}]`; a new one needs a brand or part number. */
export interface HardwareSourceIn {
  brand?: string | null;
  part_number?: string | null;
  hole_mm?: number | null;
  url?: string | null;
  notes?: string | null;
}

/** Part of what a person has that fits a need: one maker and material. */
export interface HardwareHave {
  /** `null`: maker not known. */
  source: HardwareSource | null;
  material: string | null;
  quantity: number;
}

/** One maker's share of a person's stock of an entry. */
export interface HardwareStockPart {
  id: number;
  /** `null`: maker not known. */
  source: HardwareSource | null;
  quantity: number;
  unit_cost: number | null;
  location: { id: number; name: string } | null;
  notes: string | null;
  updated_at: string;
}

/** A person's stock of one entry. */
export interface HardwareStockOut {
  hardware: HardwareOut;
  /** The size: the same in every material and finish. */
  base_key: string;
  owner: { id: number; name: string };
  can_edit: boolean;
  /** Of the parts listed: with a place filter, that place's. */
  total: number;
  total_everywhere: number;
  /** Of the size, in all materials and finishes. */
  size_total: number;
  parts: HardwareStockPart[];
}

export interface HardwareStockPage {
  items: HardwareStockOut[];
  next_cursor: string | null;
  total: number;
}

/** Fields left out stay; `null` clears. */
export interface HardwareStockPatchIn {
  /** Sets the amount. Not together with `add`. */
  quantity?: number;
  /** Changes the amount; may be negative. */
  add?: number;
  unit_cost?: number | null;
  location_id?: number | null;
  notes?: string | null;
}

/** One of `hardware_id`, `spec` or `text`, and one of `quantity` or `add`. */
export interface HardwareStockEntryIn extends HardwareStockPatchIn {
  hardware_id?: number;
  /** A typed size: its catalogue entry is added if there is none. */
  spec?: HardwareSpec;
  /** A part as written, such as "M3x8 socket head". */
  text?: string;
  /** The maker; none: not known. Only with `hardware_id`. */
  source_id?: number | null;
  /** In place of `source_id`; added to the entry if new. */
  brand?: string | null;
  part_number?: string | null;
}

export interface HardwareStockSaveIn {
  entries: HardwareStockEntryIn[];
}

export interface HardwareStockResult {
  index: number;
  status: "saved" | "invalid";
  /** The row in `stock.parts`. */
  stock_id?: number | null;
  stock?: HardwareStockOut | null;
  error?: {
    code:
      | "invalid"
      | "unknown_hardware"
      | "unknown_source"
      | "unknown_location"
      | "below_zero"
      | "duplicate";
    message: string;
  } | null;
}

export interface HardwareStockSaveOut {
  results: HardwareStockResult[];
}

/** The 409 `not_enough` of Finish build. */
export interface HardwareStockShort {
  stock_id: number;
  name: string;
  have: number;
  asked: number;
}

export interface HardwareStockEvent {
  type: "hardware_stock.updated";
  user_id: number;
}

export interface HardwareFile {
  id: number;
  name: string;
  kind: "cad" | "document" | "image" | "other";
  size: number;
  /** Of one maker only; null: of every maker. */
  source_id: number | null;
  /** Of the pack it came from. */
  licenses?: HardwarePackRef["licenses"];
  /** Where this file came from (http/https). */
  source_url?: string | null;
  /** Of this file. */
  license?: string | null;
  /** The one guides draw. */
  drawn?: boolean;
  /** Chosen to be drawn and not converted: the one drawn before stays. */
  cad_state: "pending" | "failed" | null;
  cad_error: string | null;
}
/** `p` of the file is at `rotation * (unit * p) + seat`. */
export interface HardwareCadPose {
  unit: "mm" | "inch";
  rotation: [number, number, number, number];
  seat: GuideVector;
}
export interface HardwareCad {
  file_id: number;
  name: string;
  state: "pending" | "ready" | "failed";
  error: string | null;
  pose: HardwareCadPose | null;
  /** False: the guessed pose wants a look. */
  pose_sure: boolean;
  size_differs: boolean;
  /** Along the part's axis, mm, as posed; `null` until converted. */
  length: number | null;
  /** GLB in the file's own axes and unit. */
  mesh_url: string | null;
  by: string | null;
  can_edit: boolean;
}
/** `PATCH /api/hardware/{id}/cad`; only what is sent changes. */
export type HardwareCadPatch = Partial<HardwareCadPose> & { file_id?: number; source_id?: number };

/** A part typed in `q` that no entry is; adding `spec` makes it. */
export interface HardwareSuggestion {
  spec: HardwareSpec;
  name: string;
  standard: string | null;
  shape: HardwareShape | null;
  note?: string | null;
  dimensions?: Record<string, HardwareSize>;
  holes?: Record<string, HardwareSize>;
  holes_note?: string | null;
  seat?: string | null;
}
/** `GET /api/hardware?q=&category=&kind=&cursor=&page_size=`, common sizes first. */
export interface HardwarePage {
  items: HardwareOut[];
  total: number;
  next_cursor: string | null;
  suggested: HardwareSuggestion[];
  /** Fields made out of a part typed only in part, to fill the form in. */
  understood: Record<string, string | number | boolean> | null;
  /** A hint for printing, in none of the holes. */
  print_allowance?: HardwareSize | null;
  /** How to go on when nothing was found. */
  hint?: string | null;
}

/** `GET /api/hardware/kinds`. */
export interface HardwareKindCount {
  category: HardwareCategory;
  /** Of a custom one. */
  kind: string | null;
  count: number;
}

/**
 * The nominal form of a bought part, mm. Frame: the seat is at 0 and z runs along a
 * place's `axis`, out of the hole. z turns onto `axis` by the shortest arc (axis -z: 180
 * degrees about y), after `turn` degrees about z. 4 sides start at 45 degrees, 6 at 0.
 */
export interface HardwareShape {
  length: number;
  solids: HardwareSolid[];
  tone: "steel" | "dark" | "brass" | "magnet";
}
export type HardwareSolid =
  /** A closed `[r, z]` outline turned about z; `sides` 6: hexagon, r to its corners; 4: square. */
  | {
      kind: "lathe";
      profile: [number, number][];
      sides: 6 | 4 | 32;
      /** Points with r up to this stay on a circle: a nut's round hole. */
      round?: number;
    }
  /** Centred on the axis; `z` is the middle of its height. */
  | { kind: "box"; size: GuideVector; z: number };

export type GuideVector = [number, number, number];
export interface GuideCamera {
  /** From the target towards the camera. */
  direction: GuideVector;
  up?: GuideVector | null;
  target?: GuideVector | null;
  distance?: number | null;
}
export interface GuideAdd {
  component: string;
  /** 0-based placement indices; absent = all. */
  placements?: number[] | null;
}
export interface GuideMove extends GuideAdd {
  /** Offsets from the assembled place; first = start, last = rest. */
  path: GuideVector[];
}
/** The pieces of one bought item that appear in an action. */
export interface GuidePlace {
  /** Unique in the guide, and no component's id; moves name it as `component`. */
  id: string;
  /** id of a catalogue item of the guide. */
  item: string;
  /** One seat point per piece, assembly coordinates, mm. */
  at: GuideVector[];
  /** Out of the hole, towards where the piece comes from; unit length. */
  axis: GuideVector;
  /** Degrees about the axis. */
  turn?: number | null;
  /** Offsets from the seat, last = 0; absent: slides in along `axis`. */
  path?: GuideVector[] | null;
}
export interface GuideAction {
  id: string;
  text: string;
  adds: GuideAdd[];
  moves: GuideMove[];
  places?: GuidePlace[];
  camera?: GuideCamera | null;
}
export interface GuideStep {
  id: string;
  title: string;
  text?: string | null;
  minutes?: number | null;
  difficulty?: "easy" | "medium" | "hard" | null;
  warnings: string[];
  photos: { path: string; caption?: string | null }[];
  hardware: { item: string; quantity: number; where?: string | null }[];
  parts: { part: string; quantity: number }[];
  actions: GuideAction[];
}
export interface GuideSection {
  id: string;
  title: string;
  steps: GuideStep[];
}
export interface GuideNote {
  id: string;
  title: string;
  text: string;
}
export interface GuidePart {
  id: string;
  name: string;
  ref: { path: string; part?: string | null };
  quantity: number;
  material?: string | null;
  color?: string | null;
  print_notes?: string | null;
}
export interface GuideItem {
  id: string;
  hardware_id?: number | null;
  name?: string | null;
  details?: string | null;
  quantity: number;
  unit?: string | null;
  unit_cost?: number | null;
  url?: string | null;
  notes?: string | null;
  /** This maker only; absent: any. */
  source_id?: number | null;
  /** Write only, library API and MCP: in place of `hardware_id`, adds the entry. */
  spec?: string | HardwareSpec | null;
  /** Write only, in place of `source_id`. */
  brand?: string | null;
  part_number?: string | null;
  /** Read only: the maker `source_id` names. */
  source?: HardwareSource | null;
}
export interface GuideTool {
  id: string;
  name: string;
  used_for?: string | null;
}
export interface GuideIn {
  notes: GuideNote[];
  parts: GuidePart[];
  items: GuideItem[];
  tools: GuideTool[];
  sections: GuideSection[];
  /** On save: take referenced files that changed as the new ones. */
  accept_changed?: boolean;
}
export interface GuideWarning {
  code:
    | "part_unused"
    | "part_count"
    | "item_unused"
    | "item_count"
    | "file_missing"
    | "file_changed"
    | "photo_missing"
    | "component_missing"
    | "component_unused"
    | "places_moved"
    | "place_count"
    | "more";
  message: string;
  where: Partial<Record<"section" | "step" | "action" | "part" | "item", string | null>>;
}
export type GuideTickKind = "step" | "part" | "item" | "tool";
/** The signed-in user's ticks, ids by kind. */
export type GuideProgress = Record<GuideTickKind, string[]>;

export interface GuideOut extends Omit<GuideIn, "parts" | "items" | "accept_changed"> {
  version: number;
  revision_id: number;
  parts: (GuidePart & { status: "ok" | "changed" | "missing" | "pending"; file_id: number | null })[];
  items: (GuideItem & { name: string; hardware: HardwareOut | null })[];
  warnings: GuideWarning[];
  can_edit: boolean;
}

/** A step without its texts and movements. */
export interface GuideStepSummary {
  id: string;
  title: string;
  /** The guide version that last changed the step. */
  version: number;
  minutes?: number | null;
  difficulty?: GuideStep["difficulty"];
  action_count: number;
  /** Action ids, in order. */
  actions: string[];
  parts: GuideStep["parts"];
  hardware: { item: string; quantity: number }[];
  /** Paths. */
  photos: string[];
  /** Placements named by component id; `null`: all. */
  components: Record<string, number[] | null>;
  /** Pieces placed in the step's actions, by item id. */
  placed?: { item: string; count: number }[];
  open_comments?: number;
}
export interface GuideOutlineSection {
  id: string;
  title: string;
  steps: GuideStepSummary[];
}
export interface GuideOutline extends Omit<GuideOut, "sections" | "warnings"> {
  sections: GuideOutlineSection[];
  /** `null` while being worked out. */
  warning_count: number | null;
  open_comments?: number;
}
export interface GuideComment {
  id: number;
  /** `null`: on the whole guide. */
  step_id: string | null;
  /** Plain text, written by a person. */
  body: string;
  author: { id: number; name: string } | null;
  created_at: string;
  resolved_at: string | null;
  resolved_by: { id: number; name: string } | null;
  can_edit: boolean;
  can_resolve: boolean;
  can_delete: boolean;
}
export type GuideCommentState = "open" | "resolved" | "all";
export interface GuideCommentsPage {
  items: GuideComment[];
  next_cursor: string | null;
}
export interface GuideProjectCounts {
  added: number;
  updated: number;
  unchanged: number;
}
export interface GuideStepFull extends GuideStep {
  section: string;
  version: number;
}
interface GuidePage {
  version: number;
  revision_id: number;
  next_cursor: string | null;
}
export interface GuideStepsPage extends GuidePage {
  steps: GuideStepFull[];
}
export interface GuideMotionAction {
  id: string;
  step: string;
  adds: GuideAdd[];
  moves: GuideMove[];
  places?: GuidePlace[];
  camera?: GuideCamera | null;
}
export interface GuideMotionPage extends GuidePage {
  actions: GuideMotionAction[];
}
export interface GuideWarningsPage extends GuidePage {
  warnings: GuideWarning[];
}
export type GuideOperation =
  | { op: "replace_notes"; notes: GuideNote[] }
  | { op: "replace_parts"; parts: GuidePart[] }
  | { op: "replace_items"; items: GuideItem[] }
  | { op: "replace_tools"; tools: GuideTool[] }
  | { op: "put_section"; section: { id: string; title: string }; position?: number | null }
  | { op: "move_section"; section: string; position: number }
  | { op: "delete_section"; section: string }
  | { op: "put_step"; section: string; step: GuideStep; position?: number | null }
  | { op: "move_step"; step: string; section: string; position?: number | null }
  | { op: "delete_step"; step: string }
  | { op: "clear" };
export interface GuidePatchIn {
  operations: GuideOperation[];
  accept_changed?: boolean;
}
export interface GuidePatchOut {
  version: number;
  revision_id: number;
  /** Written by this change. */
  steps: (GuideStepSummary & { section: string })[];
  removed: string[];
  /** About what the change touched. */
  warnings: GuideWarning[];
}

// -- print progress and total cost (backend/app/schemas/builds.py) ---------

/** What to print for the missing ones: a sliced file and one of its plates. */
export interface GuideBuildPrint {
  file_id: number;
  plate: number;
  /** How many of this part one run gives. */
  gives: number;
  runs: number;
}

export interface GuideBuildPart {
  /** The guide part's id. */
  id: string;
  needed: number;
  /** Not cut at `needed`. */
  done: number;
  printing: number;
  queued: number;
  missing: number;
  ticked: boolean;
  /** `null`: nothing sliced yet. Given with `runs: 0` when nothing is missing. */
  print: GuideBuildPrint | null;
}

export interface GuideBuildItem {
  id: string;
  needed: number;
  ticked: boolean;
  /** `null`: no price. */
  cost: number | null;
  hardware_id: number | null;
  /** The maker the line names. */
  source: HardwareSource | null;
  /** Named maker only: stock of an unknown maker, which does not count. */
  unknown_maker: number;
  /** All own stock that fits, by maker and material, whatever other lines take. */
  have: HardwareHave[];
  /** Sum of `have`; `null`: a custom item. */
  have_total: number | null;
  /** This line's share of it, so no part counts twice; `null`: a custom item. */
  assigned: number | null;
  to_buy: number;
  /** The stock rows assigned: what Finish would take. */
  assigned_stock: {
    stock_id: number;
    name: string;
    source: HardwareSource | null;
    material: string | null;
    quantity: number;
  }[];
}

export type UnpricedReason = "not_sliced" | "no_cost" | "no_price";

/** A line the total leaves out. `Id` is a string in a guide, a number in a project. */
export interface Unpriced<Id = string> {
  kind: "part" | "item";
  id: Id;
  name: string;
  reason: UnpricedReason;
}

export interface GuideBuildCost {
  print: number;
  bought: number;
  total: number;
  /** Nothing is `unpriced`. */
  complete: boolean;
  currency: string;
  unpriced: Unpriced[];
}

export interface GuideBuild {
  /** `null`: no build row yet. */
  id: number | null;
  copies: number;
  started_at: string | null;
  /** Older plates are still being read; counts may rise. */
  reading: boolean;
  parts: GuideBuildPart[];
  items: GuideBuildItem[];
  cost: GuideBuildCost;
  /** The newest finished build; `can_undo` is false while another is open. */
  last_finished: { id: number; finished_at: string; can_undo: boolean } | null;
}

export interface GuideBuildPutIn {
  copies: number;
}

export interface GuideBuildFinishIn {
  build: number | null;
  /** As the build was read: the same finish sent again is answered as the first was. */
  started_at: string | null;
  copies: number;
  /** Stock to lower, each `quantity > 0`; may be empty. */
  take: { item_id?: string | null; stock_id: number; quantity: number }[];
}

export interface GuideBuildFinishOut {
  id: number;
  finished_at: string;
  used: GuideBuildUsed[];
}

/** What a finished build took from stock. */
export interface GuideBuildUsed {
  item_id: string | null;
  hardware_id: number;
  name: string;
  /** Empty: not known. */
  maker: string;
  quantity: number;
}

/** `GET .../guide/builds?cursor=&limit=`: own finished builds, newest first. */
export interface GuideFinishedBuilds {
  items: (GuideBuildFinishOut & { copies: number })[];
  next_cursor: number | null;
}

/**
 * Query/mutation hooks for slicer profiles, print recipes, and sidecar
 * health (backend `app.api.profiles`, P6 "slicer, profiles and dispatch"
 * plan, Task 9). Mirrors `materials.ts`'s hooks shape.
 */
import { keepPreviousData, queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type {
  PlateOut,
  PrintRecipe,
  PrintRecipeIn,
  ProfileCompare,
  ProfileImportResult,
  ProfileKind,
  ProfileListOut,
  ProfileSaveAsIn,
  ProfileSettings,
  ProfileSettingsPatch,
  SettingOverrides,
  SettingsBaseKind,
  SliceJob,
  SlicerHealth,
  SlicerProfile,
} from "@/api/types";

/** Scope shared by the profile/recipe/pipeline lists (backend `scope` params). */
export interface ProfileScope {
  printerId?: number;
  nozzle?: number;
  layer?: number;
  q?: string;
  /** Include out-of-scope rows (flagged `in_scope: false`). */
  all?: boolean;
  /** Hide stock presets that have a user copy. */
  dedup?: boolean;
}

function profilesQueryKey(kind?: ProfileKind, scope?: ProfileScope, full = true) {
  return ["profiles", kind ?? "all", scope ?? null, full] as const;
}

/** `GET /profiles?kind=&full=1` envelope (items + `total`/`nozzle_source`).
 * `full=1` by default: the table and `RecipeForm` (bed types) need `data`. */
export function useProfileList(kind?: ProfileKind, scope?: ProfileScope, options?: { full?: boolean }) {
  const full = options?.full ?? true;
  return useQuery({
    queryKey: profilesQueryKey(kind, scope, full),
    queryFn: () => {
      const params = new URLSearchParams();
      if (full) params.set("full", "1");
      if (kind) params.set("kind", kind);
      if (scope?.printerId != null) params.set("printer_id", String(scope.printerId));
      if (scope?.nozzle != null) params.set("nozzle_mm", String(scope.nozzle));
      if (scope?.layer != null) params.set("layer_height_mm", String(scope.layer));
      if (scope?.q) params.set("q", scope.q);
      if (scope?.all) params.set("show_all", "1");
      if (scope?.dedup) params.set("dedup", "1");
      return api.get<ProfileListOut>(`/profiles?${params.toString()}`);
    },
    placeholderData: keepPreviousData,
  });
}

/** Items only, for callers that don't need the envelope. */
export function useProfiles(kind?: ProfileKind, scope?: ProfileScope) {
  const query = useProfileList(kind, scope);
  return { ...query, data: query.data?.items };
}

export function useProfile(id: number | null | undefined) {
  return useQuery({
    queryKey: ["profiles", "detail", id] as const,
    queryFn: () => api.get<SlicerProfile>(`/profiles/${id}`),
    enabled: id != null,
  });
}

/** Resolved (inheritance-flattened) settings of one profile, with tab/group map. */
export function useProfileSettings(id: number | null | undefined) {
  return useQuery({
    queryKey: ["profiles", "settings", id] as const,
    queryFn: () => api.get<ProfileSettings>(`/profiles/${id}/settings`),
    enabled: id != null,
  });
}

/** Write overrides (`set`) / drop them back to inherited (`reset`). */
export function useUpdateProfileSettings(id: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (patch: ProfileSettingsPatch) =>
      api.patch<ProfileSettings>(`/profiles/${id}/settings`, patch),
    onSuccess: (data) => {
      queryClient.setQueryData(["profiles", "settings", id], data);
      invalidateProfiles(queryClient);
    },
  });
}

/** "Save as new": a new user profile inheriting the same parent + overrides. */
export function useSaveProfileAs(id: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ProfileSaveAsIn) =>
      api.post<ProfileSettings>(`/profiles/${id}/settings/save-as`, body),
    onSuccess: () => invalidateProfiles(queryClient),
  });
}

/** Side-by-side resolved values of 2-8 same-kind profiles. */
export function useCompareProfiles(ids: number[]) {
  return useQuery({
    queryKey: ["profiles", "compare", ...ids] as const,
    queryFn: () => api.get<ProfileCompare>(`/profiles/compare?ids=${ids.join(",")}`),
    enabled: ids.length >= 2,
  });
}

/** Profiles changed: refresh lists and the resolved settings of every recipe. */
export function invalidateProfiles(queryClient: ReturnType<typeof useQueryClient>) {
  void queryClient.invalidateQueries({ queryKey: ["profiles"] });
  void queryClient.invalidateQueries({ queryKey: [...RECIPES_KEY, "settings"] });
}

export function useImportProfiles() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: { bundle: File } | { fromSidecar: true; all?: boolean }) => {
      if ("fromSidecar" in payload) {
        // `all: false` (default) limits the sync to the configured printers' models.
        return api.post<ProfileImportResult>("/profiles/import", {
          from_sidecar: true,
          all: payload.all ?? false,
        });
      }
      const form = new FormData();
      form.set("bundle", payload.bundle);
      return api.postForm<ProfileImportResult>("/profiles/import", form);
    },
    onSuccess: () => invalidateProfiles(queryClient),
  });
}

/** Prefix of every recipes query key; mutations invalidate by this. */
const RECIPES_KEY = ["recipes"] as const;

export interface RecipeScope extends ProfileScope {
  compatibleOnly?: boolean;
}

/** A bare number is the legacy `printerId` signature: the backend annotates
 * each recipe with `compatible` / `incompatible_reason` for that printer. */
export function useRecipes(arg?: number | RecipeScope) {
  const scope: RecipeScope = typeof arg === "number" ? { printerId: arg } : (arg ?? {});
  return useQuery({
    queryKey: [...RECIPES_KEY, scope.printerId ?? null, scope.nozzle ?? null, scope.layer ?? null, scope.compatibleOnly ?? false, scope.q ?? ""] as const,
    queryFn: () => {
      const params = new URLSearchParams();
      if (scope.printerId != null) params.set("printer_id", String(scope.printerId));
      if (scope.nozzle != null) params.set("nozzle_mm", String(scope.nozzle));
      if (scope.layer != null) params.set("layer_height_mm", String(scope.layer));
      if (scope.compatibleOnly) params.set("compatible_only", "1");
      if (scope.q) params.set("q", scope.q);
      const qs = params.toString();
      return api.get<PrintRecipe[]>(qs ? `/recipes?${qs}` : "/recipes");
    },
    placeholderData: keepPreviousData,
  });
}

/** What a recipe prints with: its resolved process + filament profiles. */
export interface RecipeSettings {
  settings: EmbeddedValues;
  filaments: EmbeddedFilament[];
  printer_settings_id: string | null;
  print_settings_id: string | null;
}

export function useRecipeSettings(recipeId: number | null | undefined) {
  return useQuery({
    queryKey: [...RECIPES_KEY, "settings", recipeId ?? null] as const,
    queryFn: () => api.get<RecipeSettings>(`/recipes/${recipeId}/settings`),
    enabled: recipeId != null,
  });
}

export function useSaveRecipe() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, payload }: { id?: number; payload: PrintRecipeIn }) =>
      id != null
        ? api.patch<PrintRecipe>(`/recipes/${id}`, payload)
        : api.post<PrintRecipe>("/recipes", payload),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: RECIPES_KEY }),
  });
}

export interface RecipeFromSettingsIn {
  name: string;
  overrides?: SettingOverrides;
  printer_id?: number;
}

/** Saves a file's own settings (plus optional overrides) as a recipe. Errors:
 * 409 `recipe_name_taken` / `profile_name_taken`, 422 `file_settings_unavailable` /
 * `file_settings_printer_profile_unresolved`, 404. */
export function useSaveRecipeFromSettings(fileId: number | null) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: RecipeFromSettingsIn) => api.post<PrintRecipe>(`/files/${fileId}/recipe-from-settings`, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: RECIPES_KEY });
      invalidateProfiles(queryClient); // it creates process/filament profiles
    },
  });
}

export function useDeleteRecipe() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.delete<void>(`/recipes/${id}`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: RECIPES_KEY });
      invalidateProfiles(queryClient); // its generated profiles are deleted with it
    },
  });
}

export const slicerHealthQueryOptions = queryOptions({
  queryKey: ["slicer", "health"] as const,
  queryFn: () => api.get<SlicerHealth>("/slicer/health"),
});

export function useSlicerHealth() {
  return useQuery(slicerHealthQueryOptions);
}

// -- standalone slice jobs (backend `app.api.slice_jobs`) --------------------

const ACTIVE_SLICE_STATES = ["queued", "running"];

/** `POST /files/{id}/slice` -- slices a file with a recipe, no queue entry. */
export function useStartSlice() {
  return useMutation({
    meta: { silentError: true },
    mutationFn: ({
      fileId,
      recipeId,
      plate,
      force,
      base,
      overrides,
      printerId,
    }: {
      fileId: number;
      printerId?: number | null;
      /** Only sent for base=recipe (base=file needs no recipe). */
      recipeId?: number | null;
      plate?: number | null;
      force?: boolean;
      base?: SettingsBaseKind;
      overrides?: SettingOverrides | null;
    }) =>
      api.post<SliceJob>(`/files/${fileId}/slice`, {
        ...(recipeId != null ? { recipe_id: recipeId } : {}),
        plate: plate ?? null,
        ...(force ? { force: true } : {}),
        ...(printerId != null ? { printer_id: printerId } : {}),
        ...(base ? { base } : {}),
        ...(overrides && Object.keys(overrides).length > 0 ? { overrides } : {}),
      }),
  });
}

export interface BedFit {
  status: "fits" | "rotated" | "too_large" | "unknown";
  fits: boolean;
  /** Fits only turned 90 degrees (a too_large result when the slicer won't orient). */
  rotated: boolean;
  dims: [number, number, number] | null;
  /** axis -> mm over the usable bed. */
  overflow: Record<string, number>;
  required_bed: [number, number] | null;
  required_height: number | null;
  bed: [number, number] | null;
  height: number | null;
}

/** `GET /models/{slug}/files/{id}/bed-fit?printer_id=` -- does the part fit the printer's bed? */
export function useBedFit(
  slug: string | undefined,
  fileId: number,
  { printerId, recipeId, plate = null }: { printerId: number | null; recipeId: number | null; plate?: number | null },
) {
  return useQuery({
    queryKey: ["bed-fit", slug, fileId, printerId, recipeId, plate] as const,
    queryFn: () => {
      // The recipe's own printer profile is what the slice guard checks.
      const q = (recipeId != null ? `recipe_id=${recipeId}` : `printer_id=${printerId}`) + (plate ? `&plate=${plate}` : "");
      return api.get<BedFit>(`/models/${slug}/files/${fileId}/bed-fit?${q}`);
    },
    enabled: !!slug && (recipeId != null || printerId != null),
    retry: false,
    staleTime: 60_000,
  });
}

/** `GET /slice-jobs/{id}`, polled while the job is queued/running (the SSE
 * `slice.updated` event invalidates it sooner). */
export function useSliceJob(id: string | null) {
  return useQuery({
    queryKey: ["slice-job", id] as const,
    queryFn: () => api.get<SliceJob>(`/slice-jobs/${id}`),
    enabled: id != null,
    // A 403/404 (job deleted with its file, or not ours) never recovers.
    retry: (count, err) => !(err instanceof ApiError && (err.status === 403 || err.status === 404)) && count < 2,
    refetchInterval: (query) => {
      if (query.state.status === "error") return false;
      return query.state.data && !ACTIVE_SLICE_STATES.includes(query.state.data.state) ? false : 2000;
    },
  });
}

/** `DELETE /slice-jobs/{id}` -- cancels a queued/running slice job. */
export function useCancelSliceJob() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.delete<SliceJob>(`/slice-jobs/${id}`),
    onSuccess: (job) => queryClient.setQueryData(["slice-job", job.id], job),
  });
}

/** `GET /files/{id}/bed-fit` -- slug-free twin of `useBedFit` for the print wizard. */
export function useFileBedFit(
  fileId: number | null,
  { printerId, recipeId, plate = null }: { printerId: number | null; recipeId: number | null; plate?: number | null },
  enabled = true,
) {
  return useQuery({
    queryKey: ["bed-fit", "file", fileId, printerId, recipeId, plate] as const,
    queryFn: () => {
      const q = (recipeId != null ? `recipe_id=${recipeId}` : `printer_id=${printerId}`) + (plate ? `&plate=${plate}` : "");
      return api.get<BedFit>(`/files/${fileId}/bed-fit?${q}`);
    },
    enabled: enabled && fileId != null && (recipeId != null || printerId != null),
    retry: false,
    staleTime: 60_000,
  });
}

/** `GET /files/{id}` -- format, blob hash and plates (sliced or unsliced), for the plate pickers. */
export interface FilePlates {
  format: string;
  rel_path?: string;
  blob_hash?: string;
  plates?: PlateOut[] | null;
  /** A raw 3MF's own process settings (what a recipe's process profile replaces). */
  embedded?: EmbeddedSettings | null;
}
export interface EmbeddedFilament {
  slot: number;
  settings_id: string | null;
  type: string | null;
  /** "#RRGGBB" */
  colour: string | null;
}
export interface EmbeddedValues {
  layer_height: number | null;
  /** "15%" */
  sparse_infill_density: string | null;
  sparse_infill_pattern: string | null;
  wall_loops: number | null;
  top_shell_layers: number | null;
  bottom_shell_layers: number | null;
  enable_support: boolean | null;
  support_type: string | null;
  brim_type: string | null;
}
export interface EmbeddedSettings {
  layer_height: number | null;
  nozzle_mm?: number | null;
  print_settings_id: string | null;
  printer_settings_id: string | null;
  /** Canonical model key of printer_settings_id, null when unknown. */
  printer_model_key?: string | null;
  has_gcode?: boolean;
  filaments?: EmbeddedFilament[];
  settings?: EmbeddedValues | null;
}
export function useFilePlates(fileId: number | null, enabled = true) {
  return useQuery({
    queryKey: ["files", "format", fileId] as const,
    queryFn: () => api.get<FilePlates>(`/files/${fileId}`),
    enabled: enabled && fileId != null,
  });
}

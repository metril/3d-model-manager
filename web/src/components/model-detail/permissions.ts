import type { useAuth } from "@/api/auth";
import type { ModelDetail } from "@/api/types";
import { isOwnerOrAdmin } from "@/lib/permissions";

/** The server lets only the creator or an admin change a model and its files,
 * and both also need `library:write`. */
export function canEditModel(auth: ReturnType<typeof useAuth>, model: Pick<ModelDetail, "created_by_user_id">) {
  return (
    auth.can("library:write") &&
    (auth.can("admin") || (model.created_by_user_id != null && model.created_by_user_id === auth.data?.id))
  );
}

/** A slice-only job adds its output to the model, so it is the creator's or an
 * admin's. Others still slice by printing or queueing. */
export function canSliceModel(auth: ReturnType<typeof useAuth>, model: Pick<ModelDetail, "created_by_user_id">) {
  return auth.can("printers:print") && isOwnerOrAdmin(auth.data, model.created_by_user_id);
}

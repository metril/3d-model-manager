import type { useAuth } from "@/api/auth";
import type { ProjectSummary } from "@/api/projects";

/** Mirrors the API: changing a project is limited to its creator or an admin,
 * and most changes also need `library:write`. */
export function ownsProject(auth: ReturnType<typeof useAuth>, project: Pick<ProjectSummary, "created_by_user_id">) {
  return auth.can("admin") || (project.created_by_user_id != null && project.created_by_user_id === auth.data?.id);
}

export function canEditProject(auth: ReturnType<typeof useAuth>, project: Pick<ProjectSummary, "created_by_user_id">) {
  return auth.can("library:write") && ownsProject(auth, project);
}

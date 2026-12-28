/** The round holes of a version's assembly, for placing hardware. Searched in
 * the background: event `assembly.holes` reads them again. */
import { useEffect, useMemo } from "react";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/api/client";
import type { AssemblyHolesPage } from "@/api/types";

export function useAssemblyHoles(revisionId: number, enabled: boolean) {
  const queryClient = useQueryClient();
  const query = useInfiniteQuery({
    queryKey: ["assembly-holes", revisionId],
    queryFn: ({ pageParam, signal }) =>
      api.get<AssemblyHolesPage>(
        `/revisions/${revisionId}/assembly/holes?limit=500${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`,
        { signal },
      ),
    initialPageParam: "",
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    enabled,
  });
  const { data, error, hasNextPage, isFetching, isError, fetchNextPage, refetch } = query;
  useEffect(() => {
    if (enabled && hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [enabled, data, hasNextPage, isFetching, isError, fetchNextPage]);
  // The assembly changed under the cursor: from the start.
  useEffect(() => {
    if (error instanceof ApiError && error.code === "assembly_changed")
      void queryClient.resetQueries({ queryKey: ["assembly-holes", revisionId] });
  }, [error, queryClient, revisionId]);
  const holes = useMemo(() => data?.pages.flatMap((p) => p.holes) ?? [], [data]);
  const first = data?.pages[0];
  return {
    holes,
    loading: enabled && !data && !isError,
    failedToLoad: isError,
    retry: () => void refetch(),
    pending: first?.pending.length ?? 0,
    failed: first?.failed.length ?? 0,
    incomplete: first?.incomplete.length ?? 0,
  };
}

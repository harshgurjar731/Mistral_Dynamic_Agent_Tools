import { useQuery } from "@tanstack/react-query";
import { QK } from "@/api/queryKeys";
import { settingsApi } from "@/api/settings";

/** Backend features the interface offers only when on (GET /api/settings/public → features). */
export function useFeatures() {
  const query = useQuery({
    queryKey: QK.publicConfig(),
    queryFn: settingsApi.public,
    staleTime: 60_000,
  });
  return query.data?.features ?? {};
}

/** HTTP connectors from OpenAPI documents (Mistral preview, HTTP_CONNECTORS_ENABLED). */
export function useHttpConnectors(): boolean {
  return Boolean(useFeatures().http_connectors);
}

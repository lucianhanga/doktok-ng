import { apiFetch } from "./client";
import type { IngestionJobInfo } from "../scan/trackerLogic";

export function fetchIngestionJobs(
  token: string,
  opts: { limit?: number; offset?: number } = {},
): Promise<IngestionJobInfo[]> {
  const params = new URLSearchParams();
  params.set("limit", String(opts.limit ?? 200));
  if (opts.offset) params.set("offset", String(opts.offset));
  return apiFetch<IngestionJobInfo[]>(`/api/v1/ingestion/jobs?${params.toString()}`, { token });
}

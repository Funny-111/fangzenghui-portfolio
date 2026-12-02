export type ApiCall = <T>(path: string, method?: string, body?: unknown, signal?: AbortSignal) => Promise<T>;

export type QueryResult = {
  query_id: string; status: string;
  rows?: Record<string, string | number | null>[];
  message?: string; sql?: string; parameters?: Record<string, string>;
  metric?: { name: string; formula: string; unit: string; aliases: string[] };
  scope?: string; config_version?: number; policy_version?: number; source_version?: number;
  created_at?: number; coverage?: string; note?: string;
};

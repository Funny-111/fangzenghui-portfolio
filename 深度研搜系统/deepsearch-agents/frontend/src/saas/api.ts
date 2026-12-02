export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message); }
}

export function csrfToken() {
  return document.cookie.split("; ").find(value => value.startsWith("saas_csrf="))?.split("=")[1] || "";
}

export async function api<T>(path: string, space = "", init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (space) headers.set("X-Space-ID", space);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  if (init.method && !["GET", "HEAD"].includes(init.method)) headers.set("X-CSRF-Token", csrfToken());
  const response = await fetch(`/api${path}`, { ...init, headers, credentials: "same-origin" });
  const result = await response.json();
  if (!response.ok) throw new ApiError(response.status, result.code, result.message || "请求失败");
  return result as T;
}

export async function downloadReport(id: string, space: string, format: "md" | "pdf") {
  const response = await fetch(`/api/reports/${id}/export?format=${format}`, { headers: { "X-Space-ID": space }, credentials: "same-origin" });
  if (!response.ok) throw new Error("下载失败或访问权限已变更");
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.href = url; anchor.download = `research-${id}.${format}`; anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

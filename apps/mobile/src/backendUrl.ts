export interface BackendUrlInputs {
  envUrl?: string | null;
  configBackendUrl?: unknown;
  hostUri?: string | null;
  platform?: string | null;
}

function stripTrailingSlashes(url: string): string {
  return url.replace(/\/+$/, "");
}

function hostnameOf(raw: string): string | null {
  const noScheme = raw.trim().replace(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//, "");
  const hostPort = noScheme.split("/")[0] ?? "";
  if (hostPort.startsWith("[")) {
    const end = hostPort.indexOf("]");
    return end > 0 ? hostPort.slice(1, end) : null;
  }
  const host = hostPort.split(":")[0];
  return host || null;
}

function isLoopbackHost(host: string | null): boolean {
  return !!host && (host === "127.0.0.1" || host === "::1" || host.toLowerCase() === "localhost");
}

export function resolveBackendUrl(inputs: BackendUrlInputs): string {
  const env = inputs.envUrl?.trim();
  if (env) return stripTrailingSlashes(env);

  if (typeof inputs.configBackendUrl === "string") {
    const configured = inputs.configBackendUrl.trim();
    if (configured && !isLoopbackHost(hostnameOf(configured))) {
      return stripTrailingSlashes(configured);
    }
  }

  if (inputs.platform === "android") return "http://10.0.2.2:8000";
  if (inputs.platform === "ios") return "http://127.0.0.1:8000";

  const devHost = inputs.hostUri ? hostnameOf(inputs.hostUri) : null;
  if (devHost && !isLoopbackHost(devHost)) return `http://${devHost}:8000`;

  return "http://127.0.0.1:8000";
}

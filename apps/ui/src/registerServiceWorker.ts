/**
 * Register the app-shell service worker (#1120) so Chrome can treat DokTok as an installable PWA.
 * Only runs in production builds (never during `vite dev`, where cached modules would go stale).
 */
export function registerAppServiceWorker(
  nav: Pick<Navigator, "serviceWorker"> | undefined = typeof navigator !== "undefined"
    ? navigator
    : undefined,
  isProd: boolean = import.meta.env.PROD,
): Promise<ServiceWorkerRegistration | null> {
  if (!isProd || !nav?.serviceWorker) return Promise.resolve(null);
  return nav.serviceWorker
    .register("/sw.js", { scope: "/" })
    .catch(() => null);
}

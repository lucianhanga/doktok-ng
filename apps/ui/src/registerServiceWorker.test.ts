import { expect, test, vi } from "vitest";
import { registerAppServiceWorker } from "./registerServiceWorker";

test("registers /sw.js at root scope in production builds", async () => {
  const register = vi.fn(async () => ({ scope: "/" } as ServiceWorkerRegistration));
  const nav = { serviceWorker: { register } } as unknown as Navigator;
  const res = await registerAppServiceWorker(nav, true);
  expect(res).toEqual({ scope: "/" });
  expect(register).toHaveBeenCalledWith("/sw.js", { scope: "/" });
});

test("never registers in dev mode or when serviceWorker unsupported; swallows errors", async () => {
  const register = vi.fn(async () => { throw new Error("denied"); });
  const nav = { serviceWorker: { register } } as unknown as Navigator;
  expect(await registerAppServiceWorker(nav, false)).toBeNull();
  expect(register).not.toHaveBeenCalled();
  expect(await registerAppServiceWorker(undefined, true)).toBeNull();
  expect(await registerAppServiceWorker(nav, true)).toBeNull();
});

import { useEffect, useRef, useState } from "react";

import { useAuthBlobUrl, useLazyAuthBlobUrl } from "./authMedia";

/**
 * An <img> that loads its bytes through the global fetch instead of the src attribute.
 *
 * Plain <img src="/api/..."> carries no Authorization header, so with password login enabled
 * media endpoints answer 401. Bytes are fetched via the (session-patched) fetch and shown
 * via a blob object URL.
 *
 * Default (immediate) mode fetches on mount via useAuthBlobUrl and revokes on unmount/src change
 * (used for full-size page images and non-thumbnail media).
 * `lazy` defers fetching until near the viewport via IntersectionObserver (rootMargin 350px;
 * eager fallback when unavailable). `cached` loads immediately (no observer) for visible or
 * above-the-fold thumbnails. Both share the bounded, priority-queued, two-tier thumbnail cache.
 */
type AuthImgProps = Omit<React.ImgHTMLAttributes<HTMLImageElement>, "src"> & {
  src: string;
  lazy?: boolean;
  cached?: boolean;
  /** Optional cache-busting version token (e.g. ingested_at + status) appended to cache identity. */
  cacheKey?: string;
};

export function AuthImg(props: AuthImgProps) {
  const { lazy = false, cached = false, cacheKey, ...rest } = props;
  if (lazy) return <LazyAuthImg {...rest} cacheKey={cacheKey} />;
  if (cached) return <CachedAuthImg {...rest} cacheKey={cacheKey} />;
  return <ImmediateAuthImg {...rest} />;
}

function useNotifyOnError(error: boolean, onError?: React.ImgHTMLAttributes<HTMLImageElement>["onError"]) {
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  useEffect(() => {
    if (error) onErrorRef.current?.({} as React.SyntheticEvent<HTMLImageElement>);
  }, [error]);
}

function ImmediateAuthImg({
  src,
  onError,
  ...rest
}: Omit<AuthImgProps, "lazy" | "cached" | "cacheKey">) {
  const { blobUrl, error } = useAuthBlobUrl(src);

  useNotifyOnError(error, onError);

  if (!blobUrl) return null;
  return <img src={blobUrl} onError={onError} {...rest} />;
}

function CachedAuthImg({
  src,
  cacheKey = "",
  onError,
  ...rest
}: Omit<AuthImgProps, "lazy" | "cached">) {
  const { blobUrl, error } = useLazyAuthBlobUrl(src, cacheKey, "high");

  useNotifyOnError(error, onError);

  return (
    <span className="auth-img-box">
      {blobUrl ? (
        <img src={blobUrl} onError={onError} {...rest} />
      ) : (
        <span className="auth-img-placeholder" aria-hidden="true" />
      )}
    </span>
  );
}

function LazyAuthImg({
  src,
  cacheKey = "",
  onError,
  ...rest
}: Omit<AuthImgProps, "lazy" | "cached">) {
  const wrapRef = useRef<HTMLSpanElement>(null);
  const hasObserver =
    typeof IntersectionObserver !== "undefined" &&
    typeof IntersectionObserver.prototype?.observe === "function";
  const [near, setNear] = useState(() => !hasObserver);

  useEffect(() => {
    if (near || !hasObserver) return;
    const el = wrapRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting || entry.intersectionRatio > 0)) {
          setNear(true);
          observer.disconnect();
        }
      },
      { rootMargin: "350px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [near, hasObserver]);

  const { blobUrl, error } = useLazyAuthBlobUrl(near ? src : null, cacheKey, "normal");

  useNotifyOnError(error, onError);

  return (
    <span ref={wrapRef} className="auth-img-box">
      {blobUrl ? (
        <img src={blobUrl} onError={onError} {...rest} />
      ) : (
        <span className="auth-img-placeholder" aria-hidden="true" />
      )}
    </span>
  );
}

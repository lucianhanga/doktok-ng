import { useEffect, useRef, useState } from "react";

import { useAuthBlobUrl, useLazyAuthBlobUrl } from "./authMedia";

/**
 * An <img> that loads its bytes through the global fetch instead of the src attribute.
 *
 * Plain <img src="/api/..."> carries no Authorization header, so with password login enabled
 * media endpoints would answer 401. Bytes are fetched via the (session-patched) fetch and shown
 * via a blob object URL.
 *
 * Default (immediate) mode fetches on mount via useAuthBlobUrl and revokes on unmount/src change.
 * Pass `lazy` (used by Thumbnails) to defer fetching until the card approaches the viewport via
 * IntersectionObserver (rootMargin 350px; eager fallback when unavailable) and share a bounded,
 * reference-aware thumbnail cache so background polls and remounts never re-download unchanged blobs.
 */
type AuthImgProps = Omit<React.ImgHTMLAttributes<HTMLImageElement>, "src"> & {
  src: string;
  lazy?: boolean;
  /** Optional cache-busting version token (e.g. ingested_at + status) appended to cache identity. */
  cacheKey?: string;
};

export function AuthImg(props: AuthImgProps) {
  const { lazy = false, cacheKey, ...rest } = props;
  if (lazy) return <LazyAuthImg {...rest} cacheKey={cacheKey} />;
  return <ImmediateAuthImg {...rest} />;
}

function ImmediateAuthImg({
  src,
  onError,
  ...rest
}: Omit<AuthImgProps, "lazy" | "cacheKey">) {
  const { blobUrl, error } = useAuthBlobUrl(src);

  useEffect(() => {
    if (error) onError?.({} as React.SyntheticEvent<HTMLImageElement>);
  }, [error, onError]);

  if (!blobUrl) return null;
  return <img src={blobUrl} onError={onError} {...rest} />;
}

function LazyAuthImg({
  src,
  cacheKey = "",
  onError,
  ...rest
}: Omit<AuthImgProps, "lazy">) {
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

  const { blobUrl, error } = useLazyAuthBlobUrl(near ? src : null, cacheKey);

  useEffect(() => {
    if (error) onError?.({} as React.SyntheticEvent<HTMLImageElement>);
  }, [error, onError]);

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

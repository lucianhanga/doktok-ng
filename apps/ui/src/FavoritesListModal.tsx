import { useEffect, useState } from "react";
import { AuthImg } from "./AuthImg";
import { documentThumbnailUrl } from "./api";
import {
  getFavoriteBuckets,
  subscribeBucketPrefs,
  toggleBucketFavorite,
  type FavoriteBucket,
} from "./chatBucketPrefs";

export function FavoritesListModal({
  onClose,
  onOpenDocument,
}: {
  onClose: () => void;
  onOpenDocument?: (id: string) => void;
}) {
  const [favs, setFavs] = useState<FavoriteBucket[]>(() => getFavoriteBuckets());

  useEffect(() => subscribeBucketPrefs(() => setFavs(getFavoriteBuckets())), []);
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      className="flm-back"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="flm-modal" role="dialog" aria-modal="true" aria-label="Favorites">
        <div className="flm-head">
          <h3 className="flm-title">Favorites</h3>
          <button type="button" className="cdb-close" aria-label="Close favorites" onClick={onClose}>
            ✕
          </button>
        </div>
        {favs.length === 0 ? (
          <p className="muted flm-empty">
            No favorite document buckets yet. After an answer in Simple chat, click <strong>Favorite</strong> on a
            document bucket to add it here.
          </p>
        ) : (
          <div className="flm-list">
            {favs.map((f) => (
              <div key={f.key} className="flm-card">
                <div className="flm-card-head">
                  <div>
                    <div className="flm-card-title">★ {f.title}</div>
                    <div className="flm-card-meta muted">
                      {f.docIds.length} {f.docIds.length === 1 ? "document" : "documents"}
                      {f.good ? " · marked Good" : ""} · {new Date(f.createdAt).toLocaleDateString()}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="cdb-abtn"
                    aria-label={`Remove ${f.title} from favorites`}
                    onClick={() =>
                      toggleBucketFavorite({ key: f.key, title: f.title, docIds: f.docIds })
                    }
                  >
                    Unstar
                  </button>
                </div>
                <div className="flm-thumbs">
                  {f.docIds.slice(0, 6).map((id) => (
                    <button
                      key={id}
                      type="button"
                      className="flm-thumb-btn"
                      aria-label={`Open document ${id}`}
                      onClick={() => {
                        if (onOpenDocument) {
                          onClose();
                          onOpenDocument(id);
                        }
                      }}
                    >
                      <AuthImg cached src={documentThumbnailUrl(id)} className="flm-thumb-img" alt="" />
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";

import { useAuth } from "../auth/AuthContext";
import { fetchIngestionJobs } from "../api/ingestion";
import { fetchDocument } from "../api/documentDetail";
import { fetchDocumentFeatures } from "../api/features";
import {
  isTerminalTrackedState,
  pollTrackedItem,
  type TrackedUpload,
} from "./trackerLogic";
import { notifyIngestion } from "./notify";

export type { TrackedState, TrackedUpload } from "./trackerLogic";

const POLL_MS = 4000;
const MAX_ITEMS = 200;

interface Tracker {
  uploads: TrackedUpload[];
  track: (filename: string, uploadStartedAt?: number) => void;
  dismiss: (id: string) => void;
  clearFinished: () => void;
}

const TrackerContext = createContext<Tracker>({
  uploads: [],
  track: () => {},
  dismiss: () => {},
  clearFinished: () => {},
});

export function useIngestionTracker(): Tracker {
  return useContext(TrackerContext);
}

export function IngestionTrackerProvider({ children }: { children: React.ReactNode }) {
  const { token } = useAuth();
  const [uploads, setUploads] = useState<TrackedUpload[]>([]);
  const uploadsRef = useRef(uploads);
  uploadsRef.current = uploads;
  const seq = useRef(0);
  const inFlightRef = useRef(false);

  const track = useCallback((filename: string, uploadStartedAt?: number) => {
    if (!filename) return;
    seq.current += 1;
    const now = Date.now();
    const item: TrackedUpload = {
      id: `up-${seq.current}`,
      filename,
      state: "queued",
      createdAt: now,
      uploadStartedAt: uploadStartedAt ?? now,
    };
    setUploads((prev) => [item, ...prev].slice(0, MAX_ITEMS));
  }, []);

  const dismiss = useCallback((id: string) => {
    setUploads((prev) => prev.filter((u) => u.id !== id));
  }, []);

  const clearFinished = useCallback(() => {
    setUploads((prev) => prev.filter((u) => !isTerminalTrackedState(u.state)));
  }, []);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;

    async function pollOnce() {
      if (inFlightRef.current) return;
      const active = uploadsRef.current.filter((u) => !isTerminalTrackedState(u.state));
      if (active.length === 0) return;
      inFlightRef.current = true;
      try {
        const jobs = await fetchIngestionJobs(token!, { limit: 200 });
        const linkedThisTick = new Set<string>();
        for (const item of active) {
          if (cancelled) return;
          const othersClaimed = new Set<string>(linkedThisTick);
          for (const other of uploadsRef.current) {
            if (other.id !== item.id && other.jobId) othersClaimed.add(other.jobId);
          }
          try {
            const next = await pollTrackedItem(item, jobs, othersClaimed, token!, {
              fetchDocument: (id, t) => fetchDocument(id, t),
              fetchFeatures: (ids, t) => fetchDocumentFeatures(ids, t),
            });
            if (cancelled) return;
            if (next.jobId) linkedThisTick.add(next.jobId);
            if (next.state !== item.state || next.detail !== item.detail || next.jobId !== item.jobId) {
              setUploads((prev) => prev.map((u) => (u.id === item.id ? next : u)));
              if (next.state === "ready" || next.state === "failed") {
                void notifyIngestion(item.filename, next.state === "ready", next.detail);
              }
            }
          } catch {
            // Transient poll errors keep the current state; per-item timeout bounds them.
          }
        }
      } catch {
        // Jobs list fetch failed transiently; retry on the next tick.
      } finally {
        inFlightRef.current = false;
      }
    }

    void pollOnce();
    const id = setInterval(() => void pollOnce(), POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [token]);

  return (
    <TrackerContext.Provider value={{ uploads, track, dismiss, clearFinished }}>
      {children}
    </TrackerContext.Provider>
  );
}

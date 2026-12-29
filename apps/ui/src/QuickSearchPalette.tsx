import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { search, type SearchHit } from "./api";
import { useBackLayer } from "./backLayers";
import { fetchMyHistory, type SearchHistoryItem } from "./historyApi";
import "./quickSearch.css";

type PaletteTab = "documents" | "commands";
type CommandTarget = "search" | "history" | "chat";

type PaletteOption =
  | { key: string; kind: "doc"; docId: string; label: string; meta: string }
  | { key: string; kind: "recent"; item: SearchHistoryItem; label: string; meta: string }
  | { key: string; kind: "command"; target: CommandTarget; label: string };

export interface QuickSearchPaletteProps {
  open: boolean;
  onClose: () => void;
  onOpenDocument: (documentId: string) => void;
  onRerunSavedSearch: (item: SearchHistoryItem) => void;
  onNavigate: (view: CommandTarget) => void;
}

const COMMANDS: Array<{ label: string; target: CommandTarget }> = [
  { label: "Go to Search", target: "search" },
  { label: "Go to History", target: "history" },
  { label: "Open chat", target: "chat" },
];

export function QuickSearchPalette(props: QuickSearchPaletteProps) {
  const { open, onClose } = props;
  const closeLayer = useBackLayer(open, onClose, "quick-search");
  if (!open) return null;
  return <QuickSearchDialog {...props} closeLayer={closeLayer} />;
}

function QuickSearchDialog({
  onClose,
  onOpenDocument,
  onRerunSavedSearch,
  onNavigate,
  closeLayer,
}: Omit<QuickSearchPaletteProps, "open"> & { closeLayer: () => void }) {
  const [tab, setTab] = useState<PaletteTab>("documents");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchHit[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  const [recent, setRecent] = useState<SearchHistoryItem[]>([]);
  const [recentLoaded, setRecentLoaded] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const docsTabRef = useRef<HTMLButtonElement | null>(null);
  const commandsTabRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const previousFocus = document.activeElement as HTMLElement | null;
    inputRef.current?.focus();
    return () => {
      previousFocus?.focus?.();
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchMyHistory({ limit: 6 })
      .then((res) => {
        if (!cancelled) {
          setRecent(res.searches.slice(0, 6));
          setRecentLoaded(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setRecent([]);
          setRecentLoaded(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const trimmed = query.trim();
    if (tab !== "documents" || !trimmed) {
      setResults([]);
      setSearching(false);
      setSearchFailed(false);
      setActiveIndex(0);
      return;
    }
    setSearching(true);
    setSearchFailed(false);
    setActiveIndex(0);
    let cancelled = false;
    let controller: AbortController | null = null;
    const timer = window.setTimeout(() => {
      controller = new AbortController();
      search(trimmed, controller.signal, { record: false })
        .then((hits) => {
          if (!cancelled) {
            setResults(hits.slice(0, 8));
            setActiveIndex(0);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setResults([]);
            setSearchFailed(true);
          }
        })
        .finally(() => {
          if (!cancelled) setSearching(false);
        });
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      controller?.abort();
    };
  }, [query, tab]);

  const options: PaletteOption[] =
    tab === "commands"
      ? COMMANDS.filter((c) =>
          c.label.toLowerCase().includes(query.trim().toLowerCase()),
        ).map((c) => ({ key: `cmd-${c.target}`, kind: "command", label: c.label, target: c.target }))
      : query.trim()
        ? results.map((hit) => ({
            key: `doc-${hit.chunk_id}-${hit.document_id}`,
            kind: "doc",
            docId: hit.document_id,
            label: hit.title || hit.original_filename || hit.document_id,
            meta: hit.original_filename || hit.document_id,
          }))
        : recent.map((item) => ({
            key: `recent-${item.id}`,
            kind: "recent",
            item,
            label: item.query,
            meta: item.result_count != null ? `${item.result_count} results` : "Search",
          }));

  const boundedActive = options.length > 0 ? Math.min(activeIndex, options.length - 1) : 0;

  function choose(index: number) {
    const option = options[index];
    if (!option) return;
    onClose();
    if (option.kind === "doc") onOpenDocument(option.docId);
    else if (option.kind === "recent") onRerunSavedSearch(option.item);
    else onNavigate(option.target);
  }

  function switchTab(next: PaletteTab, focusTab: boolean) {
    setTab(next);
    setQuery("");
    setActiveIndex(0);
    if (focusTab) {
      const target = next === "documents" ? docsTabRef.current : commandsTabRef.current;
      target?.focus();
    } else {
      inputRef.current?.focus();
    }
  }

  function onInputKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (options.length > 0) setActiveIndex(() => (boundedActive + 1) % options.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (options.length > 0) {
        setActiveIndex(() => (boundedActive - 1 + options.length) % options.length);
      }
    } else if (e.key === "Enter") {
      if (options.length > 0) {
        e.preventDefault();
        choose(boundedActive);
      }
    }
  }

  function onDialogKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeLayer();
      return;
    }
    if (e.key !== "Tab") return;
    const focusables = Array.from(
      dialogRef.current?.querySelectorAll<HTMLElement>("button:not([disabled]), input:not([disabled])") ?? [],
    );
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  const listLabel =
    tab === "commands"
      ? "Quick commands"
      : query.trim()
        ? "Document results"
        : "Recent searches";

  return createPortal(
    <div
      className="qs-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) closeLayer();
      }}
    >
      <div
        ref={dialogRef}
        className="qs-panel"
        role="dialog"
        aria-modal="true"
        aria-label="Quick search"
        onKeyDown={onDialogKeyDown}
      >
        <div className="qs-tabs" role="tablist" aria-label="Quick search mode">
          <button
            ref={docsTabRef}
            type="button"
            role="tab"
            id="qs-tab-documents"
            aria-selected={tab === "documents"}
            aria-controls="qs-tabpanel"
            className={`qs-tab${tab === "documents" ? " active" : ""}`}
            onClick={() => switchTab("documents", false)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
                e.preventDefault();
                switchTab("commands", true);
              }
            }}
          >
            Documents
          </button>
          <button
            ref={commandsTabRef}
            type="button"
            role="tab"
            id="qs-tab-commands"
            aria-selected={tab === "commands"}
            aria-controls="qs-tabpanel"
            className={`qs-tab${tab === "commands" ? " active" : ""}`}
            onClick={() => switchTab("commands", false)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
                e.preventDefault();
                switchTab("documents", true);
              }
            }}
          >
            Commands
          </button>
        </div>

        <div id="qs-tabpanel" role="tabpanel" aria-labelledby={`qs-tab-${tab}`} className="qs-body">
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-label="Quick search query"
            aria-expanded="true"
            aria-controls="qs-listbox"
            aria-activedescendant={
              options[boundedActive] ? `qs-option-${boundedActive}` : undefined
            }
            autoComplete="off"
            className="qs-input"
            placeholder={tab === "documents" ? "Search documents…" : "Filter commands…"}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={onInputKeyDown}
          />

          <div className="qs-section-label">{listLabel}</div>
          {tab === "documents" && query.trim() && searching && (
            <div className="qs-status" role="status">Searching…</div>
          )}
          {tab === "documents" && query.trim() && !searching && searchFailed && (
            <div className="qs-status" role="status">Search unavailable</div>
          )}
          {tab === "documents" && query.trim() && !searching && !searchFailed && options.length === 0 && (
            <div className="qs-status">No documents found</div>
          )}
          {tab === "documents" && !query.trim() && !recentLoaded && (
            <div className="qs-status" role="status">Loading…</div>
          )}

          <div
            id="qs-listbox"
            role="listbox"
            aria-label={listLabel}
            className="qs-list"
          >
            {options.map((option, i) => (
              <button
                key={option.key}
                id={`qs-option-${i}`}
                type="button"
                role="option"
                aria-selected={i === boundedActive}
                className={`qs-option${i === boundedActive ? " active" : ""}`}
                onMouseEnter={() => setActiveIndex(i)}
                onClick={() => choose(i)}
              >
                <span className="qs-option-title">{option.label}</span>
                {"meta" in option && <span className="qs-option-meta">{option.meta}</span>}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

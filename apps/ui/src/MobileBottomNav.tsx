import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type JSX,
  type MouseEvent,
  type RefObject,
} from "react";

export type SectionId =
  | "overview"
  | "documents"
  | "graph"
  | "memory"
  | "tags"
  | "insights"
  | "chat"
  | "activity"
  | "settings"
  | "admin"
  | "favorites"
  | "history"
  | "search";

// bottom4 shell (#1034, chosen in Epic #1032 Round 3): Overview, Documents, Chat + More.
// Activity lives inside the More sheet together with Insights, Settings, and Admin.
const MAIN_ITEMS: { id: SectionId; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "documents", label: "Documents" },
  { id: "chat", label: "Chat" },
];

const MORE_ITEMS: { id: SectionId; label: string }[] = [
  { id: "favorites", label: "Favorites" },
  { id: "tags", label: "Tags" },
  { id: "graph", label: "Knowledge Graph" },
  { id: "memory", label: "Memory" },
  { id: "insights", label: "Insights" },
  { id: "activity", label: "Activity" },
  { id: "settings", label: "Settings" },
  { id: "admin", label: "Admin" },
];

const MORE_IDS = new Set<SectionId>(MORE_ITEMS.map((item) => item.id));

function NavIcon({ id }: { id: SectionId | "more" }) {
  switch (id) {
    case "overview":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M3 10.5 12 3l9 7.5" />
          <path d="M5 9.5V20h14V9.5" />
        </svg>
      );
    case "documents":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M6 3h8l4 4v14H6z" />
          <path d="M14 3v4h4M9 12h6M9 16h6" />
        </svg>
      );
    case "chat":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M4 5h16v11H9l-5 4z" />
        </svg>
      );
    case "activity":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M3 12h4l3-7 4 14 3-7h4" />
        </svg>
      );
    case "graph":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <circle cx="12" cy="5" r="2.5" />
          <circle cx="5" cy="18" r="2.5" />
          <circle cx="19" cy="18" r="2.5" />
          <path d="M10.5 7.3 6.5 15.8M13.5 7.3l4 8.5M7.5 18h9" />
        </svg>
      );
    case "favorites":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true">
          <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
        </svg>
      );
    case "tags":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M20.6 13.4 12.8 5.6A2 2 0 0 0 11.4 5H5a1 1 0 0 0-1 1v6.4a2 2 0 0 0 .6 1.4l7.8 7.8a2 2 0 0 0 2.8 0l5.4-5.4a2 2 0 0 0 0-2.8z" />
          <circle cx="8" cy="8" r="1.3" />
        </svg>
      );
    case "memory":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M4 6h16M4 12h16M4 18h10" />
          <circle cx="19" cy="18" r="2" />
        </svg>
      );
    case "insights":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />
        </svg>
      );
    case "settings":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <circle cx="12" cy="12" r="3.2" />
          <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1" />
        </svg>
      );
    case "admin":
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M12 3 4.5 6v5.5c0 4.6 3.2 8 7.5 9.5 4.3-1.5 7.5-4.9 7.5-9.5V6z" />
        </svg>
      );
    default:
      return (
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <circle cx="5" cy="12" r="1.8" />
          <circle cx="12" cy="12" r="1.8" />
          <circle cx="19" cy="12" r="1.8" />
        </svg>
      );
  }
}

function MoreSheet({
  view,
  dialogRef,
  onClose,
  onNavClick,
}: {
  view: SectionId;
  dialogRef: RefObject<HTMLDialogElement | null>;
  onClose: () => void;
  onNavClick: (e: MouseEvent, id: SectionId) => void;
}) {
  const ref = dialogRef;
  const pointerDownOutside = useRef(false);

  const closeSheet = useCallback(() => {
    const dialog = ref.current;
    if (dialog?.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
    onClose();
  }, [onClose]);

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) {
      try {
        dialog.showModal();
      } catch {
        dialog.setAttribute("open", "");
      }
    }
    // Native dialog already closes on ESC; keep React state in sync.
    const onCancel = (e: Event) => {
      e.preventDefault();
      closeSheet();
    };
    dialog?.addEventListener("cancel", onCancel);
    return () => dialog?.removeEventListener("cancel", onCancel);
  }, [closeSheet]);

  function isOutside(e: MouseEvent<HTMLDialogElement>) {
    const rect = ref.current?.getBoundingClientRect();
    if (!rect) return false;
    return (
      e.clientX < rect.left ||
      e.clientX > rect.right ||
      e.clientY < rect.top ||
      e.clientY > rect.bottom
    );
  }

  return (
    <dialog
      ref={ref}
      id="mobile-more-sheet"
      className="mobile-more-sheet"
      aria-label="More sections"
      onPointerDown={(e) => {
        pointerDownOutside.current = isOutside(e);
      }}
      onPointerUp={(e) => {
        if (pointerDownOutside.current && isOutside(e)) {
          pointerDownOutside.current = false;
          closeSheet();
        } else {
          pointerDownOutside.current = false;
        }
      }}
    >
      <div className="mobile-more-sheet-head">
        <strong>Sections</strong>
        <button type="button" aria-label="Close sections menu" onClick={closeSheet}>
          ✕
        </button>
      </div>
      {MORE_ITEMS.map((item) => {
        const active = view === item.id;
        return (
          <a
            key={item.id}
            href={`#/${item.id}`}
            className={active ? "active" : ""}
            aria-current={active ? "page" : undefined}
            onClick={(e) => {
              const plain =
                !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey && e.button === 0;
              onNavClick(e, item.id);
              if (plain) closeSheet();
            }}
          >
            <NavIcon id={item.id} />
            <span>{item.label}</span>
          </a>
        );
      })}
    </dialog>
  );
}

export function MobileBottomNav({
  view,
  openDocOpen,
  chatUnread,
  onNavClick,
}: {
  view: SectionId;
  openDocOpen: boolean;
  chatUnread: boolean;
  onNavClick: (e: MouseEvent, id: SectionId) => void;
}) {
  const [moreOpen, setMoreOpen] = useState(false);
  const moreBtnRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const skipFirstViewEffect = useRef(true);

  const closeMore = useCallback(() => {
    setMoreOpen(false);
    moreBtnRef.current?.focus();
  }, []);

  useEffect(() => {
    if (skipFirstViewEffect.current) {
      skipFirstViewEffect.current = false;
      return;
    }
    const dialog = dialogRef.current;
    if (dialog?.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
    setMoreOpen(false);
    if (dialog) moreBtnRef.current?.focus();
  }, [view, openDocOpen]);

  const moreActive = MORE_IDS.has(view);

  return (
    <>
      <nav className="app-bottom-nav" aria-label="Mobile sections">
        {MAIN_ITEMS.map((item) => {
          const active = view === item.id && !openDocOpen;
          return (
            <a
              key={item.id}
              href={`#/${item.id}`}
              className={active ? "active" : ""}
              aria-current={active ? "page" : undefined}
              onClick={(e) => onNavClick(e, item.id)}
            >
              <NavIcon id={item.id} />
              <span>{item.label}</span>
              {item.id === "chat" && chatUnread && view !== "chat" && (
                <span className="tab-unread" aria-label="new answer" title="New answer ready" />
              )}
            </a>
          );
        })}
        <button
          ref={moreBtnRef}
          type="button"
          aria-label="More sections"
          aria-expanded={moreOpen}
          aria-controls="mobile-more-sheet"
          className={moreOpen || moreActive ? "active" : ""}
          onClick={() => setMoreOpen(true)}
        >
          <NavIcon id="more" />
          <span>More</span>
        </button>
      </nav>
      {moreOpen && (
        <MoreSheet
          view={view}
          dialogRef={dialogRef}
          onClose={closeMore}
          onNavClick={onNavClick}
        />
      )}
    </>
  );
}

/** Option E (#1054): inside the main-menu Knowledge Graph on phone, a contextual bottom bar
 * replaces the global bottom nav (Back · Graph · Duplicates · Family) with real hash links. */
export function KnowledgeGraphBottomNav({
  inner,
  backHref,
}: {
  inner: "graph" | "duplicates" | "family";
  backHref: string;
}) {
  const items: { key: "graph" | "duplicates" | "family"; label: string; href: string; icon: JSX.Element }[] = [
    {
      key: "graph",
      label: "Graph",
      href: "#/graph",
      icon: (
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <circle cx="12" cy="5" r="2.5" />
          <circle cx="5" cy="18" r="2.5" />
          <circle cx="19" cy="18" r="2.5" />
          <path d="M10.5 7.3 6.5 15.8M13.5 7.3l4 8.5M7.5 18h9" />
        </svg>
      ),
    },
    {
      key: "duplicates",
      label: "Duplicates",
      href: "#/graph/duplicates",
      icon: (
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <rect x="8" y="8" width="12" height="12" rx="2" />
          <path d="M16 4H6a2 2 0 0 0-2 2v10" />
        </svg>
      ),
    },
    {
      key: "family",
      label: "Family",
      href: "#/graph/family",
      icon: (
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <circle cx="9" cy="8" r="3" />
          <circle cx="16.5" cy="10" r="2.2" />
          <path d="M3.5 19c.5-3 2.5-4.5 5.5-4.5s5 1.5 5.5 4.5M15 15c2.3.2 4 1.5 4.5 4" />
        </svg>
      ),
    },
  ];

  return (
    <nav className="app-bottom-nav kg-context-bottom-nav" aria-label="Knowledge graph navigation">
      <a href={backHref} aria-label="Back to previous section">
        <span className="kg-ctx-back-glyph" aria-hidden="true">‹</span>
        <span>Back</span>
      </a>
      {items.map((it) => (
        <a
          key={it.key}
          href={it.href}
          className={inner === it.key ? "active" : ""}
          aria-current={inner === it.key ? "page" : undefined}
        >
          {it.icon}
          <span>{it.label}</span>
        </a>
      ))}
    </nav>
  );
}

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MouseEvent,
  type RefObject,
} from "react";

export type SectionId =
  | "overview"
  | "documents"
  | "insights"
  | "chat"
  | "activity"
  | "settings"
  | "admin";

// bottom4 shell (#1034, chosen in Epic #1032 Round 3): Overview, Documents, Chat + More.
// Activity lives inside the More sheet together with Insights, Settings, and Admin.
const MAIN_ITEMS: { id: SectionId; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "documents", label: "Documents" },
  { id: "chat", label: "Chat" },
];

const MORE_ITEMS: { id: SectionId; label: string }[] = [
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

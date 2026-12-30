import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

import {
  suggestTokens,
  type CategorySummary,
  type TagOut,
  type TokenMatch,
  type TokenSuggestion,
} from "./api";
import {
  migrateDocumentsUiPrefs,
  type DocumentsUiPrefs,
} from "./documentsState";

export const MOBILE_QUERY = "(max-width: 48rem), (pointer: coarse)";
const STATUSES = ["active", "processing", "failed", "quarantined", "duplicate"] as const;
const EMPTY_TOKENS: string[] = [];

type DocumentsFilterControlsProps = {
  prefs: DocumentsUiPrefs;
  categories: CategorySummary[];
  tags: TagOut[];
  loading: boolean;
  onChange: (prefs: DocumentsUiPrefs) => void;
  onClearAll: () => void;
  count: (draft: DocumentsUiPrefs, signal: AbortSignal) => Promise<number>;
  actions?: ReactNode;
  /** Simple mode: show inline search input next to Filters even on phone viewports (#1317). */
  inlineSearchOnMobile?: boolean;
  belowControls?: ReactNode;
  /** Simple Option A: full-width search + Filter/Sort/Layout icon buttons expanding inline bands. */
  simpleBar?: boolean;
  simpleViewIcon?: ReactNode;
  renderSimplePanel?: (panel: "sort" | "view", close: () => void) => ReactNode;
  /** Phone Advanced (D2): single command row + inline Sort/View/Tools bands + instant filter band. */
  advMobileBar?: boolean;
  renderAdvMobilePanel?: (panel: "sort" | "view" | "tools", close: () => void) => ReactNode;
};

export function useMobileFilters(): boolean {
  const [mobile, setMobile] = useState(() => window.matchMedia?.(MOBILE_QUERY).matches ?? false);
  useEffect(() => {
    const query = window.matchMedia?.(MOBILE_QUERY);
    if (!query) return;
    const update = () => setMobile(query.matches);
    update();
    if (typeof query.addEventListener === "function") {
      query.addEventListener("change", update);
      return () => query.removeEventListener("change", update);
    }
    query.addListener(update);
    return () => query.removeListener(update);
  }, []);
  return mobile;
}

function QueryInput({
  value,
  tokens,
  immediate,
  onChange,
  onSelectToken,
  onRemoveToken,
}: {
  value: string;
  tokens: string[];
  immediate: boolean;
  onChange: (query: string) => void;
  onSelectToken: (value: string, query: string) => void;
  onRemoveToken: (value: string) => void;
}) {
  const [input, setInput] = useState(value);
  const [suggestions, setSuggestions] = useState<TokenSuggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);
  const [composing, setComposing] = useState(false);
  const [status, setStatus] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const requestRef = useRef<AbortController | null>(null);
  const previousTokensRef = useRef(tokens);
  const listId = useId();
  const inputId = useId();
  const hintId = useId();
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    setInput((current) => (current.trim() === value ? current : value));
  }, [value]);

  useEffect(() => {
    if (immediate || input.trim() === value) return;
    const timer = setTimeout(() => onChangeRef.current(input.trim()), 300);
    return () => clearTimeout(timer);
  }, [immediate, input, value]);

  const visibleSuggestions = suggestions.slice(0, 8);

  function close(message?: string, preserveStatus = false) {
    requestRef.current?.abort();
    requestRef.current = null;
    setSuggestions([]);
    setOpen(false);
    setActiveIndex(null);
    if (!preserveStatus) setStatus(message ?? (open ? "Suggestions closed" : ""));
  }

  useEffect(() => {
    const prefix = input.trim();
    const tokensChanged = previousTokensRef.current !== tokens;
    previousTokensRef.current = tokens;
    close(undefined, tokensChanged);
    if (!prefix) return;
    const controller = new AbortController();
    requestRef.current = controller;
    const timer = setTimeout(() => {
      suggestTokens(prefix, tokens, controller.signal)
        .then((items) => {
          if (controller.signal.aborted || requestRef.current !== controller) return;
          const nextItems = Array.isArray(items) ? items : [];
          setSuggestions(nextItems);
          setOpen(nextItems.length > 0);
          setStatus(
            nextItems.length === 0
              ? "No suggestions"
              : `${nextItems.length} suggestion${nextItems.length === 1 ? "" : "s"} available`,
          );
        })
        .catch(() => {
          if (controller.signal.aborted || requestRef.current !== controller) return;
          setSuggestions([]);
          setOpen(false);
          setStatus("No suggestions");
        });
    }, 180);
    return () => {
      clearTimeout(timer);
      controller.abort();
      if (requestRef.current === controller) requestRef.current = null;
    };
  }, [input, tokens]);

  useEffect(() => {
    if (activeIndex === null) return;
    const option = document.getElementById(`${listId}-option-${activeIndex}`);
    option?.scrollIntoView?.({ block: "nearest" });
  }, [activeIndex, listId]);

  function update(next: string) {
    setInput(next);
    if (immediate) onChangeRef.current(next.trim());
  }

  function select(suggestion: TokenSuggestion) {
    onSelectToken(suggestion.value, "");
    setInput("");
    close(`Token added: ${suggestion.value}`);
    inputRef.current?.focus({ preventScroll: true });
  }

  function keydown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (composing || event.nativeEvent.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (visibleSuggestions.length === 0) return;
      event.preventDefault();
      setOpen(true);
      setActiveIndex((current) => {
        if (current === null) return event.key === "ArrowDown" ? 0 : visibleSuggestions.length - 1;
        const delta = event.key === "ArrowDown" ? 1 : -1;
        return Math.max(0, Math.min(visibleSuggestions.length - 1, current + delta));
      });
      return;
    }
    if (event.key === "Home" && open && visibleSuggestions.length > 0) {
      event.preventDefault();
      setActiveIndex(0);
      return;
    }
    if (event.key === "End" && open && visibleSuggestions.length > 0) {
      event.preventDefault();
      setActiveIndex(visibleSuggestions.length - 1);
      return;
    }
    if (event.key === "Enter" && open && activeIndex !== null) {
      event.preventDefault();
      select(visibleSuggestions[activeIndex]);
      return;
    }
    if (event.key === "Escape" && open) {
      event.preventDefault();
      close();
      return;
    }
    if (event.key === "Backspace" && input === "" && tokens.length > 0) {
      event.preventDefault();
      const token = tokens[tokens.length - 1];
      onRemoveToken(token);
      setStatus(`Token removed: ${token}`);
      inputRef.current?.focus({ preventScroll: true });
      return;
    }
    if (event.key === "Tab") {
      close();
    }
  }

  return (
    <div className="docs-query-combobox">
      <form className="docs-query" role="search" onSubmit={(event) => event.preventDefault()}>
        <label htmlFor={inputId}>
          <span className="docs-query-label">Search documents</span>
        </label>
        <span id={hintId} className="muted docs-query-hint">Title, filename, or entities</span>
        <div
          className="docs-query-control"
          onClick={(event) => {
            if (!(event.target as HTMLElement).closest("button, input")) {
              inputRef.current?.focus({ preventScroll: true });
            }
          }}
        >
          {tokens.length > 0 && (
            <ul className="docs-query-tokens" aria-label="Selected tokens">
              {tokens.map((token) => (
                <li key={token}>
                  <button
                    type="button"
                    className="docs-applied-chip"
                    aria-label={`Remove token: ${token}`}
                    onClick={() => {
                      onRemoveToken(token);
                      setStatus(`Token removed: ${token}`);
                      inputRef.current?.focus({ preventScroll: true });
                    }}
                  >
                    {token} <span aria-hidden="true">×</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          <input
            id={inputId}
            ref={inputRef}
            type="search"
            role="combobox"
            aria-label="Search documents"
            aria-describedby={hintId}
            aria-autocomplete="list"
            aria-expanded={open}
            aria-controls={listId}
            aria-activedescendant={activeIndex === null ? undefined : `${listId}-option-${activeIndex}`}
            placeholder={tokens.length > 0 ? "Type to add a value…" : "Search documents…"}
            value={input}
            onChange={(event) => update(event.target.value)}
            onKeyDown={keydown}
            onBlur={() => close()}
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={() => setComposing(false)}
          />
        </div>
        {open && (
          <ul id={listId} role="listbox" className="docs-query-suggestions">
            {visibleSuggestions.map((suggestion, index) => (
              <li
                id={`${listId}-option-${index}`}
                key={suggestion.value}
                role="option"
                aria-label={`${suggestion.value}, ${suggestion.document_count === 1 ? "1 matching document" : `${suggestion.document_count} matching documents`}`}
                aria-selected={activeIndex === index}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => select(suggestion)}
              >
                <span>
                  {input.trim() && suggestion.value.toLowerCase().startsWith(input.trim().toLowerCase()) ? (
                    <>
                      <mark>{suggestion.value.slice(0, input.trim().length)}</mark>
                      {suggestion.value.slice(input.trim().length)}
                    </>
                  ) : (
                    suggestion.value
                  )}
                </span>
                <span className="muted">
                  {suggestion.document_count === 1
                    ? "1 matching document"
                    : `${suggestion.document_count} matching documents`}
                </span>
              </li>
            ))}
          </ul>
        )}
      </form>
      <span className="visually-hidden" aria-live="polite">{status}</span>
    </div>
  );
}

function toggleValue(values: string[], value: string): string[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

export function DocumentsFilterControls({
  prefs,
  categories,
  tags,
  loading,
  onChange,
  onClearAll,
  count,
  actions,
  inlineSearchOnMobile = false,
  belowControls,
  simpleBar = false,
  simpleViewIcon,
  renderSimplePanel,
  advMobileBar = false,
  renderAdvMobilePanel,
}: DocumentsFilterControlsProps) {
  const mobile = useMobileFilters();
  const [desktopOpen, setDesktopOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [simplePanel, setSimplePanel] = useState<"filter" | "sort" | "view" | null>(null);
  const [advPanel, setAdvPanel] = useState<"filter" | "sort" | "view" | "tools" | null>(null);
  const simpleRootRef = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState<DocumentsUiPrefs>(prefs);
  const [draftCount, setDraftCount] = useState<number | null>(null);
  const desktopRef = useRef<HTMLDivElement>(null);
  const disclosureRef = useRef<HTMLDivElement>(null);
  const chipsListRef = useRef<HTMLUListElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const countGeneration = useRef(0);
  const titleId = useId();
  const matchName = useId();
  const nativePopover = useMemo(
    () =>
      typeof HTMLElement !== "undefined" &&
      "popover" in HTMLElement.prototype &&
      typeof HTMLElement.prototype.showPopover === "function" &&
      typeof HTMLElement.prototype.hidePopover === "function",
    [],
  );
  const legacyTokens = prefs.tokens ?? EMPTY_TOKENS;

  const commit = useCallback(
    (next: DocumentsUiPrefs) => onChange(migrateDocumentsUiPrefs(next)),
    [onChange],
  );

  useEffect(() => {
    setDesktopOpen(false);
    setMobileOpen(false);
    setDraftCount(null);
    setSimplePanel(null);
    setAdvPanel(null);
  }, [mobile, simpleBar, advMobileBar]);

  useEffect(() => {
    if (!simpleBar || !simplePanel) return;
    function onPointerDown(event: PointerEvent) {
      const target = event.target as Node | null;
      if (target && simpleRootRef.current && !simpleRootRef.current.contains(target)) {
        setSimplePanel(null);
      }
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setSimplePanel(null);
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [simpleBar, simplePanel]);

  useEffect(() => {
    if (!advMobileBar || !advPanel) return;
    function onPointerDown(event: PointerEvent) {
      const target = event.target as Node | null;
      if (target && simpleRootRef.current && !simpleRootRef.current.contains(target)) {
        setAdvPanel(null);
      }
    }
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setAdvPanel(null);
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [advMobileBar, advPanel]);

  useEffect(() => {
    if (nativePopover || !desktopOpen) return;
    function outside(event: MouseEvent) {
      if (desktopRef.current && !desktopRef.current.contains(event.target as Node)) {
        setDesktopOpen(false);
      }
    }
    function keydown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setDesktopOpen(false);
      triggerRef.current?.focus({ preventScroll: true });
    }
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", keydown);
    return () => {
      document.removeEventListener("mousedown", outside);
      document.removeEventListener("keydown", keydown);
    };
  }, [desktopOpen, nativePopover]);

  useEffect(() => {
    if (!desktopOpen || mobile) return;
    function onFocusIn(event: FocusEvent) {
      const target = event.target as Node | null;
      if (!target) return;
      if (disclosureRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      if (nativePopover) disclosureRef.current?.hidePopover?.();
      setDesktopOpen(false);
    }
    document.addEventListener("focusin", onFocusIn);
    return () => document.removeEventListener("focusin", onFocusIn);
  }, [desktopOpen, mobile, nativePopover]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (mobileOpen && !dialog.open) {
      try {
        dialog.showModal();
      } catch {
        dialog.setAttribute("open", "");
      }
    } else if (!mobileOpen && dialog.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
      triggerRef.current?.focus({ preventScroll: true });
    }
  }, [mobileOpen]);

  useEffect(() => {
    if (!mobileOpen) return;
    const generation = ++countGeneration.current;
    const controller = new AbortController();
    setDraftCount(null);
    const timer = setTimeout(() => {
      count(draft, controller.signal)
        .then((value) => {
          if (!controller.signal.aborted && countGeneration.current === generation) {
            setDraftCount(value);
          }
        })
        .catch(() => {
          if (!controller.signal.aborted && countGeneration.current === generation) {
            setDraftCount(null);
          }
        });
    }, 180);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [count, draft, mobileOpen]);

  function removeChipWithFocus(index: number, remove: () => void) {
    remove();
    setTimeout(() => {
      const buttons = chipsListRef.current?.querySelectorAll<HTMLButtonElement>("button");
      if (buttons && buttons.length > 0) buttons[Math.min(index, buttons.length - 1)].focus();
      else triggerRef.current?.focus({ preventScroll: true });
    }, 0);
  }

  function toggleDesktop() {
    const next = !desktopOpen;
    setDesktopOpen(next);
    const disclosure = disclosureRef.current;
    if (!nativePopover) {
      if (!next) triggerRef.current?.focus({ preventScroll: true });
      return;
    }
    if (!disclosure) return;
    if (next) disclosure.showPopover();
    else {
      disclosure.hidePopover();
      triggerRef.current?.focus({ preventScroll: true });
    }
  }

  useEffect(() => {
    if (!nativePopover) return;
    const element = disclosureRef.current;
    if (!element) return;
    function handleToggle(event: Event) {
      const target = event.currentTarget as HTMLElement;
      const isOpen = target.matches(":popover-open");
      setDesktopOpen(isOpen);
      if (!isOpen && target.contains(document.activeElement)) {
        triggerRef.current?.focus({ preventScroll: true });
      }
    }
    element.addEventListener("toggle", handleToggle);
    return () => element.removeEventListener("toggle", handleToggle);
  }, [nativePopover, mobile]);

  function openMobile() {
    setDraft(migrateDocumentsUiPrefs(prefs));
    setMobileOpen(true);
  }

  function closeMobile() {
    setMobileOpen(false);
    triggerRef.current?.focus({ preventScroll: true });
  }

  function update(updater: (current: DocumentsUiPrefs) => DocumentsUiPrefs) {
    if (mobile && !advMobileBar) setDraft((current) => migrateDocumentsUiPrefs(updater(current)));
    else commit(updater(prefs));
  }

  function updateQuery(query: string) {
    update((current) => ({ ...current, query }));
  }

  function selectToken(token: string, query: string) {
    update((current) => ({
      ...current,
      query,
      tokens: [
        ...(current.tokens ?? []).filter((item) => item.toLowerCase() !== token.toLowerCase()),
        token,
      ],
      tokenMatch: current.tokenMatch ?? "all",
    }));
  }

  function removeToken(token: string) {
    update((current) => {
      const tokens = (current.tokens ?? []).filter((item) => item !== token);
      return {
        ...current,
        tokens,
        tokenMatch: tokens.length > 0 ? (current.tokenMatch ?? "all") : "all",
      };
    });
  }

  function commitInlineQuery(query: string) {
    commit({ ...prefs, query });
  }

  function commitInlineToken(token: string, query: string) {
    commit({
      ...prefs,
      query,
      tokens: [
        ...(prefs.tokens ?? []).filter((item) => item.toLowerCase() !== token.toLowerCase()),
        token,
      ],
      tokenMatch: prefs.tokenMatch ?? "all",
    });
  }

  function removeInlineToken(token: string) {
    const tokens = (prefs.tokens ?? []).filter((item) => item !== token);
    commit({
      ...prefs,
      tokens,
      tokenMatch: tokens.length > 0 ? (prefs.tokenMatch ?? "all") : "all",
    });
  }

  function toggleTagMatch(tagMatch: TokenMatch) {
    update((current) => ({ ...current, tagMatch }));
  }

  const tagName = (id: string) => tags.find((tag) => tag.id === id)?.name ?? id;
  const chips = [
    ...(prefs.query
      ? [{ id: "query", label: `Search: ${prefs.query}`, removeLabel: `Remove query: ${prefs.query}`, remove: () => commit({ ...prefs, query: "" }) }]
      : []),
    ...prefs.statuses.map((status) => ({
      id: `status:${status}`,
      label: `Status: ${status}`,
      removeLabel: `Remove status: ${status}`,
      remove: () => commit({ ...prefs, statuses: prefs.statuses.filter((item) => item !== status) }),
    })),
    ...prefs.categories.map((category) => ({
      id: `category:${category}`,
      label: `Category: ${category}`,
      removeLabel: `Remove category: ${category}`,
      remove: () => commit({ ...prefs, categories: prefs.categories.filter((item) => item !== category) }),
    })),
    ...prefs.tags.map((tag) => ({
      id: `tag:${tag}`,
      label: `Tag: ${tagName(tag)}`,
      removeLabel: `Remove tag: ${tagName(tag)}`,
      remove: () => {
        const nextTags = prefs.tags.filter((item) => item !== tag);
        commit({ ...prefs, tags: nextTags, tagMatch: nextTags.length > 0 ? prefs.tagMatch : "all" });
      },
    })),
    ...(prefs.needsAttention
      ? [{ id: "attention", label: "Needs attention", removeLabel: "Remove needs attention filter", remove: () => commit({ ...prefs, needsAttention: false }) }]
      : []),
    ...(prefs.unidentifiable
      ? [{ id: "unidentifiable", label: "Unidentifiable", removeLabel: "Remove unidentifiable filter", remove: () => commit({ ...prefs, unidentifiable: false }) }]
      : []),
  ];

  const current = mobile && !advMobileBar ? draft : prefs;
  const categoryValues = [
    ...categories.map((category) => ({ name: category.name, count: category.document_count })),
    ...current.categories
      .filter((selected) => !categories.some((category) => category.name === selected))
      .map((name) => ({ name, count: null })),
  ];

  const fields = (
    <div className="docs-filter-fields">
      <fieldset className="docs-filter-group">
        <legend>Status</legend>
        <div className="docs-filter-option-list docs-status-options">
          {STATUSES.map((status) => (
            <label key={status}>
              <input
                type="checkbox"
                checked={current.statuses.includes(status)}
                onChange={() => update((value) => ({ ...value, statuses: toggleValue(value.statuses, status) }))}
              />
              <span className="docs-filter-option-text">{status[0].toUpperCase() + status.slice(1)}</span>
            </label>
          ))}
          <label title="Documents with a failed feature, not ones still processing">
            <input
              type="checkbox"
              checked={current.needsAttention}
              onChange={(event) => update((value) => ({ ...value, needsAttention: event.target.checked }))}
            />
            <span className="docs-filter-option-text">Needs attention</span>
          </label>
        </div>
      </fieldset>

      {categoryValues.length > 0 && (
        <fieldset className="docs-filter-group">
          <legend>Category</legend>
          <div className="docs-filter-option-list">
            {categoryValues.map((category) => (
              <label key={category.name}>
                <input
                  type="checkbox"
                  checked={current.categories.includes(category.name)}
                  onChange={() => update((value) => ({ ...value, categories: toggleValue(value.categories, category.name) }))}
                />
                <span className="docs-filter-option-text">{category.name}</span>
                {category.count !== null && (
                  <>
                    {" "}
                    <span className="docs-filter-count">{category.count}</span>
                  </>
                )}
              </label>
            ))}
          </div>
        </fieldset>
      )}

      {tags.length > 0 && (
        <fieldset className="docs-filter-group docs-filter-group-wide">
          <legend>Tags</legend>
          <div role="radiogroup" aria-label="Tag match mode" className="docs-tag-match">
            <label>
              <input
                type="radio"
                name={matchName}
                checked={current.tagMatch === "all"}
                onChange={() => toggleTagMatch("all")}
              />
              <span>All</span>
            </label>
            <label>
              <input
                type="radio"
                name={matchName}
                checked={current.tagMatch === "any"}
                onChange={() => toggleTagMatch("any")}
              />
              <span>Any</span>
            </label>
          </div>
          <div className="docs-filter-option-list">
            {tags.map((tag) => (
              <label key={tag.id}>
                <input
                  type="checkbox"
                  checked={current.tags.includes(tag.id)}
                  onChange={() => update((value) => ({ ...value, tags: toggleValue(value.tags, tag.id) }))}
                />
                <span className="docs-filter-option-text">{tag.name}</span>
              </label>
            ))}
          </div>
        </fieldset>
      )}

      <fieldset className="docs-filter-group docs-filter-group-wide">
        <legend>Document health</legend>
        <div className="docs-filter-option-list">
          <label title="Extraction succeeded but the content is not meaningful">
            <input
              type="checkbox"
              checked={current.unidentifiable}
              onChange={(event) => update((value) => ({ ...value, unidentifiable: event.target.checked }))}
            />
            <span className="docs-filter-option-text">Unidentifiable</span>
          </label>
        </div>
      </fieldset>
    </div>
  );

  const filterCount = chips.length + legacyTokens.length;

  function openAllFilters() {
    setSimplePanel(null);
    if (mobile) openMobile();
    else toggleDesktop();
  }

  const simpleFilterBand = simpleBar && simplePanel === "filter" ? (
    <div className="docs-simple-band docs-simple-filter-band" role="region" aria-label="Quick filters">
      <div className="docs-simple-band-statuses">
        {STATUSES.map((status) => (
          <label key={status} className="docs-simple-check-pill">
            <input
              type="checkbox"
              checked={prefs.statuses.includes(status)}
              onChange={() =>
                commit({ ...prefs, statuses: toggleValue(prefs.statuses, status) })
              }
            />
            <span>{status[0].toUpperCase() + status.slice(1)}</span>
          </label>
        ))}
        <label className="docs-simple-check-pill">
          <input
            type="checkbox"
            checked={prefs.needsAttention}
            onChange={(event) => commit({ ...prefs, needsAttention: event.target.checked })}
          />
          <span>Needs attention</span>
        </label>
      </div>
      <div className="docs-simple-band-foot">
        <button type="button" className="link-button" onClick={openAllFilters}>
          All filters…
        </button>
        <span className="docs-simple-band-actions">
          <button type="button" className="link-button" onClick={onClearAll}>
            Clear all
          </button>
          <button type="button" className="docs-simple-done-btn" onClick={() => setSimplePanel(null)}>
            Done
          </button>
        </span>
      </div>
    </div>
  ) : null;

  const funnelSvg = (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 3.2h12L9.6 8.4v3.9L6.4 13.6V8.4L2 3.2z" />
    </svg>
  );
  const sortArrowsSvg = (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4.5 3v10M4.5 3L2.5 5M4.5 3l2 2M11.5 13V3M11.5 13l2-2M11.5 13l-2-2" />
    </svg>
  );

  const advFilterBand = advMobileBar && advPanel === "filter" ? (
    <div className="docs-simple-band docs-adv-filter-band" role="region" aria-label="Filters panel">
      <div className="docs-adv-filter-scroll">{fields}</div>
      <div className="docs-simple-band-foot">
        <button type="button" className="link-button" onClick={onClearAll}>
          Clear all
        </button>
        <button type="button" className="docs-simple-done-btn" onClick={() => setAdvPanel(null)}>
          Done
        </button>
      </div>
    </div>
  ) : null;

  return (
    <div
      ref={simpleRootRef}
      className={
        simpleBar
          ? "docs-filter-controls docs-simple-bar"
          : advMobileBar
            ? "docs-filter-controls docs-adv-mobile-bar"
            : "docs-filter-controls"
      }
      aria-busy={loading}
    >
      <div className={simpleBar ? "docs-simple-cmd-row" : advMobileBar ? "docs-adv-cmd-row" : "docs-top-slot-contents"}>
        {(simpleBar || advMobileBar || inlineSearchOnMobile || !mobile) && (
          <QueryInput
            value={prefs.query}
            tokens={legacyTokens}
            immediate={false}
            onChange={commitInlineQuery}
            onSelectToken={commitInlineToken}
            onRemoveToken={removeInlineToken}
          />
        )}
        {simpleBar && (
          <div className="docs-simple-cmd-btns">
            <button
              type="button"
              className={`docs-simple-ic-btn${simplePanel === "filter" ? " active" : ""}`}
              aria-label={`Filters${filterCount > 0 ? ` (${filterCount})` : ""}`}
              aria-expanded={simplePanel === "filter"}
              title="Filters"
              onClick={() => setSimplePanel((p) => (p === "filter" ? null : "filter"))}
            >
              {funnelSvg}
              {filterCount > 0 && <span className="docs-simple-ic-count" aria-hidden="true">{filterCount}</span>}
            </button>
            <button
              type="button"
              className={`docs-simple-ic-btn${simplePanel === "sort" ? " active" : ""}`}
              aria-label="Sort"
              aria-expanded={simplePanel === "sort"}
              title="Sort"
              onClick={() => setSimplePanel((p) => (p === "sort" ? null : "sort"))}
            >
              {sortArrowsSvg}
            </button>
            <button
              type="button"
              className={`docs-simple-ic-btn${simplePanel === "view" ? " active" : ""}`}
              aria-label="Layout"
              aria-expanded={simplePanel === "view"}
              title="Layout"
              onClick={() => setSimplePanel((p) => (p === "view" ? null : "view"))}
            >
              {simpleViewIcon}
            </button>
          </div>
        )}
        {advMobileBar && (
          <div className="docs-simple-cmd-btns">
            <button
              type="button"
              className={`docs-simple-ic-btn${advPanel === "filter" ? " active" : ""}`}
              aria-label={`Filters${filterCount > 0 ? ` (${filterCount})` : ""}`}
              aria-expanded={advPanel === "filter"}
              title="Filters"
              onClick={() => setAdvPanel((p) => (p === "filter" ? null : "filter"))}
            >
              {funnelSvg}
              {filterCount > 0 && <span className="docs-simple-ic-count" aria-hidden="true">{filterCount}</span>}
            </button>
            <button
              type="button"
              className={`docs-simple-ic-btn${advPanel === "sort" ? " active" : ""}`}
              aria-label="Sort"
              aria-expanded={advPanel === "sort"}
              title="Sort"
              onClick={() => setAdvPanel((p) => (p === "sort" ? null : "sort"))}
            >
              {sortArrowsSvg}
            </button>
            <button
              type="button"
              className={`docs-simple-ic-btn${advPanel === "view" ? " active" : ""}`}
              aria-label="Layout"
              aria-expanded={advPanel === "view"}
              title="Layout"
              onClick={() => setAdvPanel((p) => (p === "view" ? null : "view"))}
            >
              {simpleViewIcon}
            </button>
            <button
              type="button"
              className={`docs-simple-ic-btn${advPanel === "tools" ? " active" : ""}`}
              aria-label="Tools"
              aria-expanded={advPanel === "tools"}
              title="Tools"
              onClick={() => setAdvPanel((p) => (p === "tools" ? null : "tools"))}
            >
              <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                <circle cx="3.2" cy="8" r="1.4" /><circle cx="8" cy="8" r="1.4" /><circle cx="12.8" cy="8" r="1.4" />
              </svg>
            </button>
          </div>
        )}
      </div>

      {simpleFilterBand}
      {advFilterBand}
      {simpleBar && (simplePanel === "sort" || simplePanel === "view") && renderSimplePanel && (
        <div className="docs-simple-band docs-simple-sv-band">
          {renderSimplePanel(simplePanel, () => setSimplePanel(null))}
        </div>
      )}
      {advMobileBar && advPanel && advPanel !== "filter" && renderAdvMobilePanel && (
        <div className="docs-simple-band docs-adv-band">
          {renderAdvMobilePanel(advPanel, () => setAdvPanel(null))}
        </div>
      )}

      <div className="docs-filter-disclosure" ref={desktopRef}>
        <button
          ref={triggerRef}
          type="button"
          hidden={simpleBar || advMobileBar || undefined}
          aria-expanded={mobile ? mobileOpen : desktopOpen}
          aria-haspopup="dialog"
          aria-label={`Filters${chips.length + legacyTokens.length > 0 ? ` (${chips.length + legacyTokens.length})` : ""}`}
          onClick={mobile ? openMobile : toggleDesktop}
        >
          <span aria-hidden="true">⚙</span>
          <span className="docs-action-label">Filters</span>
          {chips.length + legacyTokens.length > 0 ? ` (${chips.length + legacyTokens.length})` : ""}
        </button>
        {!mobile && (
          <div
            ref={disclosureRef}
            popover="auto"
            role="dialog"
            aria-label="Filters"
            className="docs-filter-popover"
            data-fallback={!nativePopover}
            data-open={desktopOpen}
          >
            {desktopOpen && (
              <>
                <header className="docs-filter-panel-header">
                  <div>
                    <h2>Filters</h2>
                    <p>Refine the current document set</p>
                  </div>
                  <button type="button" aria-label="Close filters" onClick={toggleDesktop}>×</button>
                </header>
                <div className="docs-filter-panel-body">{fields}</div>
                <footer className="docs-filter-panel-footer">
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => {
                      onClearAll();
                      if (nativePopover) disclosureRef.current?.hidePopover?.();
                      setDesktopOpen(false);
                      triggerRef.current?.focus({ preventScroll: true });
                    }}
                  >
                    Clear all
                  </button>
                  <button type="button" onClick={toggleDesktop}>Done</button>
                </footer>
              </>
            )}
          </div>
        )}
      </div>

      {!simpleBar && !advMobileBar && actions && <div className="docs-filter-actions">{actions}</div>}

      {chips.length > 0 && (
        <div className="docs-applied-filters">
          <ul aria-label="Applied filters" ref={chipsListRef}>
            {chips.map((chip, index) => (
              <li key={chip.id}>
                <button
                  type="button"
                  className="docs-applied-chip"
                  aria-label={chip.removeLabel}
                  onClick={() => removeChipWithFocus(index, chip.remove)}
                >
                  {chip.label} <span aria-hidden="true">×</span>
                </button>
              </li>
            ))}
          </ul>
          <button type="button" className="link-button" onClick={onClearAll}>Clear all</button>
        </div>
      )}

      {belowControls && <div className="docs-below-controls">{belowControls}</div>}

      {mobile && !advMobileBar && (
        <dialog
          ref={dialogRef}
          className="docs-filter-dialog"
          aria-labelledby={titleId}
          onCancel={(event) => {
            event.preventDefault();
            closeMobile();
          }}
          onClose={() => setMobileOpen(false)}
        >
          {mobileOpen && (
            <>
              <header className="docs-filter-dialog-head">
                <h2 id={titleId}>Filters</h2>
                <button type="button" aria-label="Close filters" onClick={closeMobile}>×</button>
              </header>
              <div className="docs-filter-dialog-body">
                {!inlineSearchOnMobile && (
                  <QueryInput
                  value={draft.query}
                  tokens={draft.tokens ?? EMPTY_TOKENS}
                  immediate
                  onChange={updateQuery}
                  onSelectToken={selectToken}
                  onRemoveToken={removeToken}
                />
                )}
                {fields}
              </div>
              <footer className="docs-filter-dialog-actions">
                <button type="button" onClick={closeMobile}>Cancel</button>
                <button
                  type="button"
                  onClick={() => {
                    commit(draft);
                    closeMobile();
                  }}
                >
                  {draftCount === null ? "Show … documents" : `Show ${draftCount} documents`}
                </button>
              </footer>
            </>
          )}
        </dialog>
      )}
    </div>
  );
}

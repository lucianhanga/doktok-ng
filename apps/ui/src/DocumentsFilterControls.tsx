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
import { loadJSON, saveJSON } from "./persist";
import { tagColor } from "./tagPalette";
import "./documentsFilterModal.css";

export const MOBILE_QUERY = "(max-width: 48rem), (pointer: coarse)";
const STATUSES = ["active", "processing", "failed", "quarantined", "duplicate"] as const;
const EMPTY_TOKENS: string[] = [];

export type FilterGroupId = "category" | "status" | "health";
export type SimpleFilterGroups = {
  order: FilterGroupId[];
  simpleVisible: Record<FilterGroupId, boolean>;
};

export const SIMPLE_FILTER_GROUPS_KEY = "doktok.docs.simpleFilterGroups.v1";
const FILTER_GROUP_IDS: FilterGroupId[] = ["category", "status", "health"];
export const DEFAULT_SIMPLE_FILTER_GROUPS: SimpleFilterGroups = {
  order: ["category", "status", "health"],
  simpleVisible: { category: true, status: true, health: true },
};

const GROUP_LABELS: Record<FilterGroupId, string> = {
  category: "Category",
  status: "Status",
  health: "Health",
};

export function sanitizeSimpleFilterGroups(value: unknown): SimpleFilterGroups {
  const raw = (value && typeof value === "object" ? value : {}) as Record<string, unknown>;
  const rawOrder = Array.isArray(raw.order) ? raw.order : [];
  const order: FilterGroupId[] = [];
  for (const item of rawOrder) {
    if (
      typeof item === "string" &&
      (FILTER_GROUP_IDS as string[]).includes(item) &&
      !order.includes(item as FilterGroupId)
    ) {
      order.push(item as FilterGroupId);
    }
  }
  for (const id of DEFAULT_SIMPLE_FILTER_GROUPS.order) {
    if (!order.includes(id)) order.push(id);
  }
  const rawVisible = (
    raw.simpleVisible && typeof raw.simpleVisible === "object" ? raw.simpleVisible : {}
  ) as Record<string, unknown>;
  const simpleVisible: Record<FilterGroupId, boolean> = {
    ...DEFAULT_SIMPLE_FILTER_GROUPS.simpleVisible,
  };
  for (const id of FILTER_GROUP_IDS) {
    if (typeof rawVisible[id] === "boolean") simpleVisible[id] = rawVisible[id];
  }
  return { order, simpleVisible };
}

export function loadSimpleFilterGroups(): SimpleFilterGroups {
  return sanitizeSimpleFilterGroups(
    loadJSON<unknown>(SIMPLE_FILTER_GROUPS_KEY, DEFAULT_SIMPLE_FILTER_GROUPS),
  );
}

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
  /** Simple Option A: full-width search + Tags/Filter/Sort/Layout icon buttons. */
  simpleBar?: boolean;
  simpleViewIcon?: ReactNode;
  renderSimplePanel?: (panel: "sort" | "view", close: () => void) => ReactNode;
  /** Phone Advanced (D2): single command row + inline Sort/View/Tools bands + modal filter. */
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

function foldText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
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
  const [simplePanel, setSimplePanel] = useState<"sort" | "view" | null>(null);
  const [advPanel, setAdvPanel] = useState<"sort" | "view" | "tools" | null>(null);
  const [filterModalOpen, setFilterModalOpen] = useState(false);
  const [customizeOpen, setCustomizeOpen] = useState(false);
  const [tagPickerOpen, setTagPickerOpen] = useState(false);
  const [draft, setDraft] = useState<DocumentsUiPrefs>(() => migrateDocumentsUiPrefs(prefs));
  const [draftCount, setDraftCount] = useState<number | null>(null);
  const [catSearch, setCatSearch] = useState("");
  const [tagSearch, setTagSearch] = useState("");
  const [groupConfig, setGroupConfig] = useState<SimpleFilterGroups>(loadSimpleFilterGroups);
  const simpleRootRef = useRef<HTMLDivElement>(null);
  const chipsListRef = useRef<HTMLUListElement>(null);
  const filterDialogRef = useRef<HTMLDialogElement>(null);
  const tagDialogRef = useRef<HTMLDialogElement>(null);
  const filterTriggerRef = useRef<HTMLButtonElement>(null);
  const tagTriggerRef = useRef<HTMLButtonElement>(null);
  const filterOpenerRef = useRef<HTMLButtonElement | null>(null);
  const tagOpenerRef = useRef<HTMLButtonElement | null>(null);
  const wasFilterOpenRef = useRef(false);
  const wasTagOpenRef = useRef(false);
  const countGeneration = useRef(0);
  const legacyTokens = prefs.tokens ?? EMPTY_TOKENS;

  const commit = useCallback(
    (next: DocumentsUiPrefs) => onChange(migrateDocumentsUiPrefs(next)),
    [onChange],
  );

  useEffect(() => {
    setSimplePanel(null);
    setAdvPanel(null);
    setFilterModalOpen(false);
    setCustomizeOpen(false);
    setTagPickerOpen(false);
    setDraftCount(null);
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
    const dialog = filterDialogRef.current;
    if (!dialog) return;
    if (filterModalOpen) {
      if (!dialog.open) {
        try {
          dialog.showModal();
        } catch {
          dialog.setAttribute("open", "");
        }
      }
    } else {
      if (dialog.open) {
        if (typeof dialog.close === "function") dialog.close();
        else dialog.removeAttribute("open");
      }
      if (wasFilterOpenRef.current) filterOpenerRef.current?.focus({ preventScroll: true });
    }
    wasFilterOpenRef.current = filterModalOpen;
  }, [filterModalOpen]);

  useEffect(() => {
    const dialog = tagDialogRef.current;
    if (!dialog) return;
    if (tagPickerOpen) {
      if (!dialog.open) {
        try {
          dialog.showModal();
        } catch {
          dialog.setAttribute("open", "");
        }
      }
    } else {
      if (dialog.open) {
        if (typeof dialog.close === "function") dialog.close();
        else dialog.removeAttribute("open");
      }
      if (wasTagOpenRef.current) tagOpenerRef.current?.focus({ preventScroll: true });
    }
    wasTagOpenRef.current = tagPickerOpen;
  }, [tagPickerOpen]);

  const draftCountPrefs = useMemo(
    () => ({
      ...prefs,
      statuses: draft.statuses,
      categories: draft.categories,
      needsAttention: draft.needsAttention,
      unidentifiable: draft.unidentifiable,
    }),
    [
      prefs,
      draft.statuses,
      draft.categories,
      draft.needsAttention,
      draft.unidentifiable,
    ],
  );

  useEffect(() => {
    if (!filterModalOpen) return;
    const generation = ++countGeneration.current;
    const controller = new AbortController();
    setDraftCount(null);
    const timer = setTimeout(() => {
      count(draftCountPrefs, controller.signal)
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
  }, [count, draftCountPrefs, filterModalOpen]);

  function openFilterModal(opener: HTMLButtonElement | null) {
    filterOpenerRef.current = opener;
    setGroupConfig(loadSimpleFilterGroups());
    setDraft(migrateDocumentsUiPrefs(prefs));
    setCatSearch("");
    setCustomizeOpen(false);
    setSimplePanel(null);
    setAdvPanel(null);
    setTagPickerOpen(false);
    setFilterModalOpen(true);
  }

  function closeFilterModal() {
    setFilterModalOpen(false);
    setCustomizeOpen(false);
  }

  function applyFilterModal() {
    commit({
      ...prefs,
      statuses: draft.statuses,
      categories: draft.categories,
      needsAttention: draft.needsAttention,
      unidentifiable: draft.unidentifiable,
    });
    closeFilterModal();
  }

  function clearDraftNonTag() {
    setDraft((current) => ({
      ...current,
      statuses: [],
      categories: [],
      needsAttention: false,
      unidentifiable: false,
    }));
  }

  function openTagPicker(opener: HTMLButtonElement | null) {
    tagOpenerRef.current = opener;
    setTagSearch("");
    setSimplePanel(null);
    setAdvPanel(null);
    setFilterModalOpen(false);
    setCustomizeOpen(false);
    setTagPickerOpen(true);
  }

  function closeTagPicker() {
    setTagPickerOpen(false);
  }

  function saveGroupConfig(next: SimpleFilterGroups) {
    const clean = sanitizeSimpleFilterGroups(next);
    saveJSON(SIMPLE_FILTER_GROUPS_KEY, clean);
    setGroupConfig(clean);
  }

  function toggleGroupVisible(id: FilterGroupId) {
    saveGroupConfig({
      ...groupConfig,
      simpleVisible: { ...groupConfig.simpleVisible, [id]: !groupConfig.simpleVisible[id] },
    });
  }

  function moveGroup(id: FilterGroupId, delta: -1 | 1) {
    const index = groupConfig.order.indexOf(id);
    const target = index + delta;
    if (index < 0 || target < 0 || target >= groupConfig.order.length) return;
    const order = [...groupConfig.order];
    order[index] = order[target];
    order[target] = id;
    saveGroupConfig({ ...groupConfig, order });
  }

  function toggleTagId(tagId: string) {
    const nextTags = toggleValue(prefs.tags, tagId);
    commit({
      ...prefs,
      tags: nextTags,
      tagMatch: nextTags.length ? prefs.tagMatch : "all",
    });
  }

  function setTagMatch(tagMatch: TokenMatch) {
    commit({ ...prefs, tagMatch });
  }

  function removeChipWithFocus(index: number, remove: () => void) {
    remove();
    setTimeout(() => {
      const buttons = chipsListRef.current?.querySelectorAll<HTMLButtonElement>("button");
      if (buttons && buttons.length > 0) buttons[Math.min(index, buttons.length - 1)].focus();
      else filterTriggerRef.current?.focus({ preventScroll: true });
    }, 0);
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

  const tagList = Array.isArray(tags) ? tags : [];
  const categoryList = Array.isArray(categories) ? categories : [];
  const tagName = (id: string) => tagList.find((tag) => tag.id === id)?.name ?? id;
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

  const categoryValues = [
    ...categoryList.map((category) => ({ name: category.name, count: category.document_count })),
    ...draft.categories
      .filter((selected) => !categoryList.some((category) => category.name === selected))
      .map((name) => ({ name, count: null })),
  ];
  const filteredCategories = categoryValues.filter((category) =>
    foldText(category.name).includes(foldText(catSearch.trim())),
  );
  const filteredTags = tagList.filter((tag) => foldText(tag.name).includes(foldText(tagSearch.trim())));

  const filterCount = chips.length + legacyTokens.length;
  const selectedTagCount = prefs.tags.length;

  const groupOrderToRender = simpleBar
    ? groupConfig.order.filter((id) => groupConfig.simpleVisible[id])
    : groupConfig.order;

  function renderGroupSection(id: FilterGroupId) {
    if (id === "category") {
      return (
        <div key={id} className="docs-fm-sec" role="group" aria-label="Category">
          <h3 className="docs-fm-sec-h">
            <span>Category</span>
            {draft.categories.length > 0 && (
              <span className="docs-fm-sel-count">{draft.categories.length} selected</span>
            )}
          </h3>
          <input
            type="search"
            className="docs-fm-input"
            placeholder="Filter categories…"
            aria-label="Filter categories"
            value={catSearch}
            onChange={(event) => setCatSearch(event.target.value)}
          />
          <div className="docs-fm-grid">
            {filteredCategories.map((category) => (
              <label key={category.name} className="docs-fm-check">
                <input
                  type="checkbox"
                  checked={draft.categories.includes(category.name)}
                  onChange={() =>
                    setDraft((current) => ({
                      ...current,
                      categories: toggleValue(current.categories, category.name),
                    }))
                  }
                />
                <span className="docs-fm-check-name">{category.name}</span>
                {category.count !== null && <span className="docs-fm-count">{category.count}</span>}
              </label>
            ))}
          </div>
          {filteredCategories.length === 0 && (
            <p className="docs-fm-empty muted">No categories match.</p>
          )}
        </div>
      );
    }
    if (id === "status") {
      return (
        <div key={id} className="docs-fm-sec" role="group" aria-label="Status">
          <h3 className="docs-fm-sec-h">
            <span>Status</span>
            {draft.statuses.length > 0 && (
              <span className="docs-fm-sel-count">{draft.statuses.length} selected</span>
            )}
          </h3>
          <div className="docs-fm-grid">
            {STATUSES.map((status) => (
              <label key={status} className="docs-fm-check">
                <input
                  type="checkbox"
                  checked={draft.statuses.includes(status)}
                  onChange={() =>
                    setDraft((current) => ({
                      ...current,
                      statuses: toggleValue(current.statuses, status),
                    }))
                  }
                />
                <span className="docs-fm-check-name">{status[0].toUpperCase() + status.slice(1)}</span>
              </label>
            ))}
          </div>
        </div>
      );
    }
    const healthSelected = (draft.needsAttention ? 1 : 0) + (draft.unidentifiable ? 1 : 0);
    return (
      <div key={id} className="docs-fm-sec" role="group" aria-label="Health">
        <h3 className="docs-fm-sec-h">
          <span>Health</span>
          {healthSelected > 0 && <span className="docs-fm-sel-count">{healthSelected} selected</span>}
        </h3>
        <div className="docs-fm-grid">
          <label className="docs-fm-check" title="Documents with a failed feature, not ones still processing">
            <input
              type="checkbox"
              checked={draft.needsAttention}
              onChange={(event) =>
                setDraft((current) => ({ ...current, needsAttention: event.target.checked }))
              }
            />
            <span className="docs-fm-check-name">Needs attention</span>
          </label>
          <label className="docs-fm-check" title="Extraction succeeded but the content is not meaningful">
            <input
              type="checkbox"
              checked={draft.unidentifiable}
              onChange={(event) =>
                setDraft((current) => ({ ...current, unidentifiable: event.target.checked }))
              }
            />
            <span className="docs-fm-check-name">Unidentifiable</span>
          </label>
        </div>
      </div>
    );
  }

  const tagSvg = (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2.5 7.5V3h4.5l6 6-4.5 4.5-6-6z" />
      <circle cx="5.5" cy="5.5" r="1" />
    </svg>
  );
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

  const tagsIconButton = (
    <button
      ref={tagTriggerRef}
      type="button"
      className={`docs-simple-ic-btn docs-tags-btn${selectedTagCount > 0 || tagPickerOpen ? " active" : ""}`}
      aria-label={`Tags${selectedTagCount > 0 ? ` (${selectedTagCount})` : ""}`}
      aria-expanded={tagPickerOpen}
      aria-haspopup="dialog"
      title="Tags"
      onClick={(event) => {
        if (tagPickerOpen) closeTagPicker();
        else openTagPicker(event.currentTarget);
      }}
    >
      {tagSvg}
      {selectedTagCount > 0 && (
        <span className="docs-simple-ic-count" aria-hidden="true">{selectedTagCount}</span>
      )}
    </button>
  );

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
            {tagsIconButton}
            <button
              ref={filterTriggerRef}
              type="button"
              className={`docs-simple-ic-btn${filterModalOpen || filterCount > 0 ? " active" : ""}`}
              aria-label={`Filters${filterCount > 0 ? ` (${filterCount})` : ""}`}
              aria-expanded={filterModalOpen}
              aria-haspopup="dialog"
              title="Filters"
              onClick={(event) => {
                if (filterModalOpen) closeFilterModal();
                else openFilterModal(event.currentTarget);
              }}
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
            {tagsIconButton}
            <button
              ref={filterTriggerRef}
              type="button"
              className={`docs-simple-ic-btn${filterModalOpen || filterCount > 0 ? " active" : ""}`}
              aria-label={`Filters${filterCount > 0 ? ` (${filterCount})` : ""}`}
              aria-expanded={filterModalOpen}
              aria-haspopup="dialog"
              title="Filters"
              onClick={(event) => {
                if (filterModalOpen) closeFilterModal();
                else openFilterModal(event.currentTarget);
              }}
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
        {!simpleBar && !advMobileBar && tagsIconButton}
      </div>

      {simpleBar && (simplePanel === "sort" || simplePanel === "view") && renderSimplePanel && (
        <div className="docs-simple-band docs-simple-sv-band">
          {renderSimplePanel(simplePanel, () => setSimplePanel(null))}
        </div>
      )}
      {advMobileBar && advPanel && renderAdvMobilePanel && (
        <div className="docs-simple-band docs-adv-band">
          {renderAdvMobilePanel(advPanel, () => setAdvPanel(null))}
        </div>
      )}

      {!simpleBar && !advMobileBar && (
        <div className="docs-filter-disclosure">
          <button
            ref={filterTriggerRef}
            type="button"
            aria-expanded={filterModalOpen}
            aria-haspopup="dialog"
            aria-label={`Filters${filterCount > 0 ? ` (${filterCount})` : ""}`}
            onClick={(event) => {
              if (filterModalOpen) closeFilterModal();
              else openFilterModal(event.currentTarget);
            }}
          >
            <span aria-hidden="true">⚙</span>
            <span className="docs-action-label">Filters</span>
            {filterCount > 0 ? ` (${filterCount})` : ""}
          </button>
        </div>
      )}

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

      <dialog
        ref={filterDialogRef}
        className="docs-filter-modal"
        role="dialog"
        aria-label="Filters"
        onCancel={(event) => {
          event.preventDefault();
          closeFilterModal();
        }}
        onClose={() => {
          if (filterModalOpen) setFilterModalOpen(false);
        }}
      >
        {filterModalOpen && (
          <>
            <header className="docs-fm-head">
              {customizeOpen && simpleBar ? (
                <>
                  <button type="button" className="docs-fm-link" onClick={() => setCustomizeOpen(false)}>
                    ← Back
                  </button>
                  <h2 className="docs-fm-title">Simple groups</h2>
                </>
              ) : (
                <>
                  <h2 className="docs-fm-title">Filters</h2>
                  <span className="docs-fm-mode">{simpleBar ? "Simple" : "Advanced"}</span>
                </>
              )}
              <span className="docs-fm-spacer" />
              {simpleBar && !customizeOpen && (
                <button type="button" className="docs-fm-link" onClick={() => setCustomizeOpen(true)}>
                  ⚙ Groups
                </button>
              )}
              <button type="button" className="docs-fm-close" aria-label="Close filters" onClick={closeFilterModal}>
                ×
              </button>
            </header>
            <div className="docs-fm-body">
              {customizeOpen && simpleBar ? (
                <div className="docs-fm-customize">
                  <p className="docs-fm-cz-help">
                    Choose which filter groups appear in Simple and their order. Advanced always shows all groups. Tags are not in filter groups.
                  </p>
                  {groupConfig.order.map((id, index) => {
                    const label = GROUP_LABELS[id];
                    return (
                      <div key={id} className="docs-fm-cz-row">
                        <label className="docs-fm-cz-label">
                          <input
                            type="checkbox"
                            checked={groupConfig.simpleVisible[id]}
                            onChange={() => toggleGroupVisible(id)}
                          />
                          <span>{label}</span>
                        </label>
                        <button
                          type="button"
                          className="docs-fm-cz-move"
                          aria-label={`Move ${label} up`}
                          disabled={index === 0}
                          onClick={() => moveGroup(id, -1)}
                        >
                          ↑
                        </button>
                        <button
                          type="button"
                          className="docs-fm-cz-move"
                          aria-label={`Move ${label} down`}
                          disabled={index === groupConfig.order.length - 1}
                          onClick={() => moveGroup(id, 1)}
                        >
                          ↓
                        </button>
                      </div>
                    );
                  })}
                  <button
                    type="button"
                    className="docs-fm-ghost docs-fm-cz-reset"
                    onClick={() => saveGroupConfig(DEFAULT_SIMPLE_FILTER_GROUPS)}
                  >
                    Reset defaults
                  </button>
                </div>
              ) : groupOrderToRender.length > 0 ? (
                groupOrderToRender.map((id) => renderGroupSection(id))
              ) : (
                <p className="docs-fm-empty muted">No filter groups selected — use Groups to choose what appears in Simple.</p>
              )}
            </div>
            <footer className="docs-fm-foot">
              {customizeOpen && simpleBar ? (
                <button type="button" className="docs-fm-link" onClick={() => setCustomizeOpen(false)}>
                  Back to filters
                </button>
              ) : (
                <button type="button" className="docs-fm-clear" onClick={clearDraftNonTag}>
                  Clear all
                </button>
              )}
              <div className="docs-fm-foot-acts">
                <button type="button" className="docs-fm-ghost" onClick={closeFilterModal}>Cancel</button>
                <button type="button" className="docs-fm-primary" onClick={applyFilterModal}>
                  {draftCount === null ? "Show … documents" : `Show ${draftCount} documents`}
                </button>
              </div>
            </footer>
          </>
        )}
      </dialog>

      <dialog
        ref={tagDialogRef}
        className="docs-tag-dialog"
        role="dialog"
        aria-label="Tags"
        onCancel={(event) => {
          event.preventDefault();
          closeTagPicker();
        }}
        onClose={() => {
          if (tagPickerOpen) setTagPickerOpen(false);
        }}
      >
        {tagPickerOpen && (
          <>
            <header className="docs-fm-head">
              <h2 className="docs-fm-title">Tags</h2>
              <span className="docs-fm-spacer" />
              <button type="button" className="docs-fm-close" aria-label="Close tags" onClick={closeTagPicker}>
                ×
              </button>
            </header>
            <div className="docs-fm-body">
              <div className="docs-tag-match-row">
                <span className="docs-tag-match-label">Match selected tags:</span>
                <div className="docs-tag-match-seg" role="group" aria-label="Tag match mode">
                  <button
                    type="button"
                    className={prefs.tagMatch === "all" ? "active" : ""}
                    aria-pressed={prefs.tagMatch === "all"}
                    onClick={() => setTagMatch("all")}
                  >
                    All
                  </button>
                  <button
                    type="button"
                    className={prefs.tagMatch === "any" ? "active" : ""}
                    aria-pressed={prefs.tagMatch === "any"}
                    onClick={() => setTagMatch("any")}
                  >
                    Any
                  </button>
                </div>
              </div>
              <input
                type="search"
                className="docs-fm-input"
                placeholder="Filter tags…"
                aria-label="Filter tags"
                value={tagSearch}
                onChange={(event) => setTagSearch(event.target.value)}
              />
              <div className="docs-tag-pick-list">
                {filteredTags.map((tag) => {
                  const selected = prefs.tags.includes(tag.id);
                  return (
                    <button
                      key={tag.id}
                      type="button"
                      className="docs-tag-pick-row"
                      aria-pressed={selected}
                      onClick={() => toggleTagId(tag.id)}
                    >
                      <span
                        className="docs-tag-pick-dot"
                        style={{ backgroundColor: tagColor(tag.color).dot }}
                        aria-hidden="true"
                      />
                      <span className="docs-tag-pick-name">{tag.name}</span>
                      <span className="docs-tag-pick-count">{tag.document_count}</span>
                      <span className="docs-tag-pick-check" aria-hidden="true">{selected ? "✓" : ""}</span>
                    </button>
                  );
                })}
                {filteredTags.length === 0 && (
                  <p className="docs-fm-empty muted">No tags match.</p>
                )}
              </div>
            </div>
            <footer className="docs-fm-foot">
              <button
                type="button"
                className="docs-fm-clear"
                onClick={() => commit({ ...prefs, tags: [] })}
              >
                Clear tags
              </button>
              <div className="docs-fm-foot-acts">
                <button type="button" className="docs-fm-primary" onClick={closeTagPicker}>Done</button>
              </div>
            </footer>
          </>
        )}
      </dialog>
    </div>
  );
}

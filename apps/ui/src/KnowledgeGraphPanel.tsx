import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import type { JSX } from "react";
import ForceGraph2D from "react-force-graph-2d";
import type { ForceGraphMethods, LinkObject, NodeObject } from "react-force-graph-2d";

import {
  decomposeEntity,
  entityDisplayName,
  fetchKgEntityDocuments,
  fetchKgNeighborhood,
  fetchKgNodes,
  fetchKgStats,
  renameEntity,
  splitEntity,
  type DokDocument,
  type KgEdge,
  type KgEntity,
  type KgNeighborhood,
  type KgStats,
} from "./api";
import { ENTITY_TYPE_META } from "./entityTypes";
import { ActionToast } from "./ActionToast";
import { useMediaQuery } from "./hooks";
import type { UiMode } from "./mode";
import { KgFlowView } from "./KgFlowView";
import { loadJSON, saveJSON } from "./persist";
import {
  ALL_KNOWN_KG_PREDICATES,
  computePredicateVisibleNodeIds,
  DEFAULT_MEANINGFUL_PREDICATES,
} from "./kgGraphFilters";
import {
  UniteEntitiesModal,
  type UniteCandidate,
  type UniteCompletedInfo,
} from "./UniteEntitiesModal";

// ---- Domain constants ----

const MAX_NODES = 200;
const KG_RAIL_WIDTH_KEY = "kg-entity-rail-width-px";
const KG_RAIL_DEFAULT_W = 240;
const KG_RAIL_MIN_W = 180;
const KG_RAIL_MAX_W = 600;
const KG_MODE_KEY = "kg-presentation-mode";
const KG_SHOW_ISOLATED_KEY = "doktok.kg.showIsolated";
type KgGraphMode = "canvas" | "flow";

function clampRailWidth(px: number, maxPx: number = KG_RAIL_MAX_W): number {
  return Math.min(maxPx, Math.max(KG_RAIL_MIN_W, Math.round(px)));
}
const LABEL_COUNT = 8; // max auto-labeled nodes beyond the focus node (Orient tier)
const SEARCH_DEBOUNCE_MS = 250;

// ---- Canvas sizing ----
// The canvas height is measured from the viewport rather than fixed, so collapsing the Insights
// sub-nav (or resizing the window) gives the graph more room. clamp(min, viewport-based, max).
const CANVAS_HEIGHT_MIN = 420;
const CANVAS_HEIGHT_MAX = 760;
// Fraction of the viewport height allotted to the canvas (leaves room for stats header, rails,
// merge queue and the app chrome above/below).
const CANVAS_HEIGHT_VH = 0.62;

function measuredCanvasHeight(): number {
  const vh = typeof window !== "undefined" ? window.innerHeight : 760;
  return Math.round(Math.min(CANVAS_HEIGHT_MAX, Math.max(CANVAS_HEIGHT_MIN, vh * CANVAS_HEIGHT_VH)));
}

// ---- Semantic zoom (Level-of-Detail) ----
// Four tiers keyed off the force-graph globalScale (k). Zooming in reveals progressively more
// information (labels -> predicates -> in-node type badges) instead of just enlarging geometry.
//   Overview (<0.75):   dots only, no labels
//   Orient   (0.75-1.5): focus + top-8 degree-ranked labels (legacy behavior)
//   Read     (1.5-3):    viewport-culled label budget (~40) + predicates on focus edges
//   Inspect  (>=3):      all in-viewport labels + all predicates + in-node type badge letters
type LodTier = "overview" | "orient" | "read" | "inspect";

const LOD_OVERVIEW_MAX = 0.75;
const LOD_ORIENT_MAX = 1.5;
const LOD_READ_MAX = 3;
// ±0.05 hysteresis dead zone at each boundary so a tiny scroll near a threshold does not flicker
// the tier back and forth.
const LOD_HYSTERESIS = 0.05;
// Label budget for the Read/Inspect tiers (viewport-culled, degree-ranked).
const LOD_LABEL_BUDGET = 40;
// Constant on-screen label size in CSS pixels (divided by globalScale so it stays constant as you
// zoom). This is the fix for "zoom just makes text bigger".
const LABEL_SCREEN_PX = 12;

// One-shot selection ripple: an expanding ink ring that plays once (450ms) when a node is selected.
const SELECT_RIPPLE_MS = 450;

// ---- "Spread" (hub declutter) ----
// A 1..6 slider scales node repulsion + link length so a dense hub fans out on demand.
const SPREAD_DEFAULT = 2;
const SPREAD_MIN = 1;
const SPREAD_MAX = 6;
const SPREAD_BASE_CHARGE = -30; // charge strength = base * spread (more negative = more repulsion)
const SPREAD_BASE_DISTANCE = 30; // link distance = base + step * spread
const SPREAD_DISTANCE_STEP = 15;

/**
 * Map a globalScale (k) to a LOD tier, applying a ±0.05 hysteresis dead zone around each boundary
 * so the tier only changes once k moves decisively past a threshold. `prev` is the current tier;
 * within a dead zone the tier is held. Pure + exported for tier-transition tests.
 */
export function tierFor(k: number, prev: LodTier | null = null): LodTier {
  const raw = (kk: number): LodTier =>
    kk < LOD_OVERVIEW_MAX ? "overview" : kk < LOD_ORIENT_MAX ? "orient" : kk < LOD_READ_MAX ? "read" : "inspect";

  const next = raw(k);
  if (!prev || next === prev) return next;

  // In the dead zone around the boundary between prev and next, hold prev.
  const boundaries: Array<{ at: number; below: LodTier; above: LodTier }> = [
    { at: LOD_OVERVIEW_MAX, below: "overview", above: "orient" },
    { at: LOD_ORIENT_MAX, below: "orient", above: "read" },
    { at: LOD_READ_MAX, below: "read", above: "inspect" },
  ];
  for (const b of boundaries) {
    const crossingThis =
      (prev === b.below && next === b.above) || (prev === b.above && next === b.below);
    if (crossingThis && Math.abs(k - b.at) < LOD_HYSTERESIS) return prev;
  }
  return next;
}

/** Max number of auto-labeled nodes (beyond the focus) for a given tier. */
function labelBudgetForTier(tier: LodTier): number {
  switch (tier) {
    case "overview":
      return 0;
    case "orient":
      return LABEL_COUNT;
    case "read":
    case "inspect":
      return LOD_LABEL_BUDGET;
  }
}

// EntityType display config lives in ./entityTypes (shared with the document Entities subtab,
// #538); the KG-specific fallback for unknown types stays local.
const KG_TYPE_OTHER = { color: "#555e6d", badge: "?", label: "Other" };

const KG_TYPE_ORDER = [
  "PERSON", "ORG", "GPE", "LOCATION", "POSTAL_CODE", "EMAIL", "URL",
  "DATE", "MONEY", "CUSTOM_TOKEN", "DOCUMENT_ID", "INVOICE_ID", "CONTRACT_ID",
];

function typeMeta(entityType: string): { color: string; badge: string; label: string } {
  return ENTITY_TYPE_META[entityType] ?? KG_TYPE_OTHER;
}

function typeColor(entityType: string): string {
  return typeMeta(entityType).color;
}

function prefersReducedMotion(): boolean {
  return Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
}

// ---- Graph node / link types ----

interface GraphNode {
  id: string;
  entityType: string;
  label: string;
  val: number;
  color: string;
  focus: boolean;
  addedAt: number;
}

interface GraphLink {
  id: string;
  // The force engine replaces string ids with node objects after the first tick.
  source: string;
  target: string;
  predicate: string;
}

/** A link endpoint id, whether it is still a string id or already a resolved node object. */
function resolveEndpointId(link: LinkObject, end: "source" | "target"): string {
  const v = (link as unknown as Record<string, unknown>)[end];
  return typeof v === "string" ? v : String((v as { id?: string })?.id ?? "");
}

// ---- Pure helper: label set ----

/**
 * Pick the set of node ids that should have their label drawn on the canvas.
 * Always includes the focus node. Fills up to maxExtra more, sorted by degree
 * (highest first), breaking ties by name.
 *
 * `visible` (optional) restricts the candidate pool to nodes currently inside the
 * viewport — this is how the Read/Inspect LOD tiers apply their ~40 label budget to
 * whatever the user has zoomed to, rather than always labeling the global top-40.
 * When omitted (Orient tier / unit tests), all nodes are candidates.
 *
 * Handles both string ids and node objects in source/target since the force
 * engine replaces string ids with node objects after the simulation starts.
 */
export function pickLabeledNodeIds(
  nodes: GraphNode[],
  links: GraphLink[],
  maxExtra: number = LABEL_COUNT,
  visible?: (n: GraphNode) => boolean,
): Set<string> {
  const labeled = new Set<string>();
  const focus = nodes.find(n => n.focus);
  if (focus) labeled.add(focus.id);

  const resolveId = (v: unknown): string => {
    if (typeof v === "string") return v;
    if (v && typeof v === "object" && "id" in v) return String((v as NodeObject).id ?? "");
    return "";
  };

  const degree = new Map<string, number>();
  for (const l of links as unknown as Array<{ source: unknown; target: unknown }>) {
    const s = resolveId(l.source);
    const t = resolveId(l.target);
    if (s) degree.set(s, (degree.get(s) ?? 0) + 1);
    if (t) degree.set(t, (degree.get(t) ?? 0) + 1);
  }

  const candidates = nodes
    .filter(n => !n.focus && (visible ? visible(n) : true))
    .sort((a, b) => {
      const d = (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0);
      return d !== 0 ? d : a.label.localeCompare(b.label);
    });

  for (const n of candidates.slice(0, maxExtra)) labeled.add(n.id);
  return labeled;
}

// ---- Collision-free label placement helpers ----

interface ScreenRect {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

function rectsOverlap(a: ScreenRect, b: ScreenRect): boolean {
  return a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;
}

function rectHitsCircle(rect: ScreenRect, cx: number, cy: number, r: number): boolean {
  const px = Math.max(rect.x0, Math.min(cx, rect.x1));
  const py = Math.max(rect.y0, Math.min(cy, rect.y1));
  const dx = px - cx;
  const dy = py - cy;
  return dx * dx + dy * dy < r * r;
}

interface LabelBoxPlan {
  x: number;
  y: number;
  w: number;
  h: number;
  tx: number;
  ty: number;
  selected: boolean;
}

// ---- Canvas color helpers (resolved at draw time so theme toggling works) ----

function canvasColors() {
  const isDark = document.documentElement.getAttribute("data-theme") !== "light";
  return {
    ink: isDark ? "#e6edf3" : "#1c2430",
    haloBg: isDark ? "rgba(13, 17, 23, 0.88)" : "rgba(255, 255, 255, 0.88)",
    link: isDark ? "rgba(255, 255, 255, 0.15)" : "rgba(0, 0, 0, 0.12)",
    predicate: isDark ? "rgba(139, 151, 168, 0.85)" : "rgba(91, 102, 117, 0.85)",
    // "Added" (root) highlight: red, tuned per background. Only meaning of red on the canvas.
    rootRing: isDark ? "#f85149" : "#cf222e",
  };
}

// ---- Component ----

export function KnowledgeGraphPanel({
  onOpenDocument,
  standalone = false,
  initialMode,
  initialSeedId,
  mode = "advanced",
}: {
  onOpenDocument?: (documentId: string) => void;
  standalone?: boolean;
  initialMode?: KgGraphMode;
  initialSeedId?: string | null;
  mode?: UiMode;
} = {}): JSX.Element {
  const [graphMode, setGraphMode] = useState<KgGraphMode>(() => {
    if (initialMode) return initialMode;
    const saved = loadJSON<string>(KG_MODE_KEY, "canvas");
    return saved === "flow" ? "flow" : "canvas";
  });
  const [flowSeedId, setFlowSeedId] = useState<string | null>(initialSeedId ?? null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const isPhone = useMediaQuery("(max-width: 640px)");
  const [phoneSheet, setPhoneSheet] = useState<"entities" | "details" | null>(null);
  const nbEntityRef = useRef<Map<string, KgEntity>>(new Map());
  const mergeEntityMapRef = useRef<Map<string, KgEntity>>(new Map());
  // Graph state -- rebuilt from refs on each neighborhood merge
  const [graphNodes, setGraphNodes] = useState<GraphNode[]>([]);
  const [graphEdges, setGraphEdges] = useState<GraphLink[]>([]);
  const [graphTotal, setGraphTotal] = useState(0); // node count BEFORE cap enforcement
  const [focusId, setFocusId] = useState<string | null>(null);
  // Entities the user has explicitly added to the graph (shown as removable/focusable chips).
  const [focusRoots, setFocusRoots] = useState<{ id: string; label: string }[]>([]);
  const [focusLoading, setFocusLoading] = useState(false);
  const [focusError, setFocusError] = useState<string | null>(null);
  const [selectedNode, setSelectedNode] = useState<{ entity: KgEntity; edges: KgEdge[] } | null>(
    null,
  );
  // Documents containing the selected entity (fetched on selection).
  const [entityDocs, setEntityDocs] = useState<DokDocument[]>([]);
  const [entityDocsTotal, setEntityDocsTotal] = useState(0);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsLoadingMore, setDocsLoadingMore] = useState(false);
  const [docsError, setDocsError] = useState<string | null>(null);
  const entityDocsSeqRef = useRef(0);
  // Legend type filter: entity types toggled OFF are hidden from the canvas (nodes + their edges).
  const [hiddenTypes, setHiddenTypes] = useState<Set<string>>(new Set());

  // Left entity rail state
  const [entityRail, setEntityRail] = useState<KgEntity[]>([]);

  // Multi-select in left entity rail to unite duplicates right from the graph browser.
  const [mergeCheckedIds, setMergeCheckedIds] = useState<Set<string>>(new Set());
  const [mergeModalItems, setMergeModalItems] = useState<UniteCandidate[] | null>(null);
  const [railNonce, setRailNonce] = useState(0);
  const [railWidth, setRailWidth] = useState<number>(() =>
    clampRailWidth(loadJSON<number>(KG_RAIL_WIDTH_KEY, KG_RAIL_DEFAULT_W)),
  );
  const [railUndo, setRailUndo] = useState<{
    message: string;
    aliasIds: string[];
    canonicalId: string;
    prevDisplayName: string | null;
    rename: boolean;
  } | null>(null);
  const [railUndoBusy, setRailUndoBusy] = useState(false);
  const [railLoading, setRailLoading] = useState(false);
  const [railError, setRailError] = useState<string | null>(null);
  const [typeFilter, setTypeFilter] = useState("");
  const [showIsolated, setShowIsolated] = useState<boolean>(() =>
    loadJSON<boolean>(KG_SHOW_ISOLATED_KEY, false),
  );
  const [enabledPredicates, setEnabledPredicates] = useState<Set<string>>(
    () => new Set(DEFAULT_MEANINGFUL_PREDICATES),
  );
  const [predFilterOpen, setPredFilterOpen] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");

  // Stats header state
  const [stats, setStats] = useState<KgStats | null>(null);
  const [statsError, setStatsError] = useState<string | null>(null);

  // Shared status message for rename/decompose actions (joining lives in Duplicates inbox).
  const [mergeMsg, setMergeMsg] = useState<{ text: string; isError: boolean } | null>(null);

  // Split state
  const [splitConfirmId, setSplitConfirmId] = useState<string | null>(null);
  const [splitPending, setSplitPending] = useState(false);
  const [splitError, setSplitError] = useState<string | null>(null);

  // Rename state: display-name override on the selected node (fix an OCR'd name).
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [renamePending, setRenamePending] = useState(false);
  // Split (decompose) state: break a fused entity into two nodes + an edge.
  const [splitOpen, setSplitOpen] = useState(false);
  const [splitA, setSplitA] = useState("");
  const [splitB, setSplitB] = useState("");
  const [splitBType, setSplitBType] = useState("POSTAL_CODE");
  const [splitPredicate, setSplitPredicate] = useState("HAS_POSTAL_CODE");
  const [splitDecomposePending, setSplitDecomposePending] = useState(false);

  // Canvas sizing
  const canvasAreaRef = useRef<HTMLDivElement>(null);
  const canvasWrapRef = useRef<HTMLDivElement>(null);
  const kgLayoutRef = useRef<HTMLDivElement>(null);
  const [canvasWidth, setCanvasWidth] = useState(600);
  const [canvasHeight, setCanvasHeight] = useState<number>(measuredCanvasHeight);
  // The three-column layout fills from its top edge to the bottom of the viewport (measured), so it
  // never overflows the page regardless of the stats header / app chrome above it.
  const [layoutHeight, setLayoutHeight] = useState<number | undefined>(undefined);

  // Latest onZoom transform, kept in a ref so viewport culling / LOD reads it during the canvas
  // draw loop WITHOUT triggering a React re-render on every zoom/pan frame.
  const transformRef = useRef<{ k: number; x: number; y: number }>({ k: 1, x: 0, y: 0 });
  // Current LOD tier, held in a ref so tierFor() can apply hysteresis against the previous tier.
  const tierRef = useRef<LodTier>("orient");
  // Cache of the labeled-id set for the current tier, so we do not recompute the degree ranking on
  // every animation frame — only when the tier or viewport window meaningfully changes.
  const labelCacheRef = useRef<{ tier: LodTier; key: string; ids: Set<string> }>({
    tier: "orient",
    key: "",
    ids: new Set(),
  });
  // Double-click detection (this react-force-graph version exposes no dblclick prop): we time
  // consecutive clicks on the same target ourselves.
  const lastNodeClickRef = useRef<{ id: string; t: number }>({ id: "", t: 0 });
  const lastBgClickRef = useRef<number>(0);
  const DOUBLE_CLICK_MS = 300;

  // Canonical graph data kept in refs so the force engine's in-place mutations
  // (source/target string -> node object) never corrupt state.
  const nodeDataRef = useRef<Map<string, { entityType: string; label: string; addedAt: number }>>(
    new Map(),
  );
  const edgeDataRef = useRef<Map<string, { srcId: string; dstId: string; predicate: string }>>(
    new Map(),
  );
  const graphRef = useRef<ForceGraphMethods | undefined>(undefined);
  const labelPlanRef = useRef<Map<string, LabelBoxPlan>>(new Map());
  const linkLabelBoxesRef = useRef<ScreenRect[]>([]);
  const nodeCirclesRef = useRef<Array<{ id: string; x: number; y: number; r: number }>>([]);
  const linkLabelCountRef = useRef(0);
  const reqRef = useRef(0);

  const reduced = useMemo(prefersReducedMotion, []);

  // "Spread" declutters a dense hub: higher = stronger node repulsion + longer links, so a
  // high-degree node's neighbors fan out instead of overlapping (the Obsidian pattern).
  const [spread, setSpread] = useState(SPREAD_DEFAULT);
  useEffect(() => {
    const g = graphRef.current;
    if (!g || graphNodes.length === 0) return;
    const charge = g.d3Force("charge") as { strength?: (s: number) => unknown } | undefined;
    const link = g.d3Force("link") as { distance?: (d: number) => unknown } | undefined;
    charge?.strength?.(SPREAD_BASE_CHARGE * spread);
    link?.distance?.(SPREAD_BASE_DISTANCE + SPREAD_DISTANCE_STEP * spread);
    if (reduced) {
      g.d3Force("center"); // no-op read; forces already applied, skip the animated reheat
    } else {
      g.d3ReheatSimulation();
    }
  }, [spread, graphNodes, reduced]);

  useEffect(() => {
    if (!standalone) saveJSON(KG_MODE_KEY, graphMode);
  }, [graphMode, standalone]);

  // Fullscreen change events fire on both enter and exit (including Esc key).
  useEffect(() => {
    const onFsChange = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  // id -> entityType, so linkVisibility can hide an edge whose endpoint type is filtered off.
  const nodeTypeById = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of graphNodes) map.set(n.id, n.entityType);
    return map;
  }, [graphNodes]);

  function toggleTypeFilter(type: string): void {
    setHiddenTypes(prev => {
      const next = new Set(prev);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  }

  const predicateVisibleNodeIds = useMemo(() => {
    const keep = new Set<string>();
    if (focusId) keep.add(focusId);
    if (selectedNode?.entity.id) keep.add(selectedNode.entity.id);
    for (const r of focusRoots) keep.add(r.id);
    return computePredicateVisibleNodeIds(
      graphEdges.map(e => ({
        src: resolveEndpointId(e as unknown as LinkObject, "source"),
        dst: resolveEndpointId(e as unknown as LinkObject, "target"),
        predicate: e.predicate,
      })),
      enabledPredicates,
      keep,
    );
  }, [graphEdges, enabledPredicates, focusId, focusRoots, selectedNode]);

  function nodeVisible(node: NodeObject): boolean {
    const gn = node as unknown as GraphNode;
    return !hiddenTypes.has(gn.entityType) && predicateVisibleNodeIds.has(gn.id);
  }

  function linkVisible(link: LinkObject): boolean {
    const pred = (link as unknown as GraphLink).predicate;
    if (!enabledPredicates.has(pred)) return false;
    if (hiddenTypes.size === 0) return true;
    const st = nodeTypeById.get(resolveEndpointId(link, "source"));
    const tt = nodeTypeById.get(resolveEndpointId(link, "target"));
    return !(st && hiddenTypes.has(st)) && !(tt && hiddenTypes.has(tt));
  }

  // Hover focus+context: hovering a node fades everything outside its 1-hop neighborhood. Kept in
  // a ref (read by the canvas draw loop each frame) so it doesn't trigger a React re-render.
  const hoverRef = useRef<{ active: boolean; id: string; ids: Set<string> }>({
    active: false,
    id: "",
    ids: new Set(),
  });
  // Node-state refs read by the canvas draw loop (no per-frame React reads): which nodes the user
  // added (roots) and which is selected, so each gets a distinct ring (kg-node-state-visuals).
  const rootIdsRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    rootIdsRef.current = new Set(focusRoots.map(r => r.id));
  }, [focusRoots]);
  const selectedIdRef = useRef<string | null>(null);
  const focusNodeIdRef = useRef<string | null>(null);
  useEffect(() => {
    focusNodeIdRef.current = focusId;
  }, [focusId]);
  // Selection ripple: one-shot animation driven by resuming the canvas redraw for its window.
  const [selectAnimating, setSelectAnimating] = useState(false);
  const selectAnimRef = useRef<{ id: string; start: number } | null>(null);
  const selectAnimTimer = useRef<number | null>(null);
  useEffect(() => {
    const newId = selectedNode?.entity.id ?? null;
    const prevId = selectedIdRef.current;
    selectedIdRef.current = newId;
    // Play a ripple only when the selection MOVES to a new node (not on deselect / re-click).
    if (newId && newId !== prevId && !prefersReducedMotion()) {
      selectAnimRef.current = { id: newId, start: performance.now() };
      setSelectAnimating(true);
      if (selectAnimTimer.current) window.clearTimeout(selectAnimTimer.current);
      selectAnimTimer.current = window.setTimeout(() => {
        selectAnimRef.current = null;
        setSelectAnimating(false);
        selectAnimTimer.current = null;
      }, SELECT_RIPPLE_MS);
    }
  }, [selectedNode]);
  useEffect(
    () => () => {
      if (selectAnimTimer.current) window.clearTimeout(selectAnimTimer.current);
    },
    [],
  );
  const adjacency = useMemo(() => {
    const map = new Map<string, Set<string>>();
    const link = (a: string, b: string) => {
      if (!map.has(a)) map.set(a, new Set());
      map.get(a)!.add(b);
    };
    for (const e of graphEdges) {
      const s = typeof e.source === "string" ? e.source : String((e.source as { id?: string })?.id ?? "");
      const t = typeof e.target === "string" ? e.target : String((e.target as { id?: string })?.id ?? "");
      link(s, t);
      link(t, s);
    }
    return map;
  }, [graphEdges]);

  function handleNodeHover(node: NodeObject | null): void {
    if (!node) {
      hoverRef.current = { active: false, id: "", ids: new Set() };
      return;
    }
    const id = String(node.id ?? "");
    hoverRef.current = {
      active: true,
      id,
      ids: new Set<string>([id, ...(adjacency.get(id) ?? [])]),
    };
  }

  function isFaded(id: string): boolean {
    return hoverRef.current.active && !hoverRef.current.ids.has(id);
  }

  // Documents containing the selected entity: resolved by NODE ID via mentions, so a merged/folded
  // entity still shows the documents that mentioned its aliases (#kg-docs fix).
  const selectedDocsId = selectedNode?.entity.id ?? null;
  useEffect(() => {
    entityDocsSeqRef.current += 1;
    if (!selectedDocsId) {
      setEntityDocs([]);
      setEntityDocsTotal(0);
      setDocsError(null);
      setDocsLoading(false);
      setDocsLoadingMore(false);
      return;
    }
    const controller = new AbortController();
    setEntityDocs([]);
    setEntityDocsTotal(0);
    setDocsLoadingMore(false);
    setDocsLoading(true);
    setDocsError(null);
    fetchKgEntityDocuments(selectedDocsId, controller.signal, { limit: 50, offset: 0 })
      .then(page => {
        if (!controller.signal.aborted) {
          setEntityDocs(page.items);
          setEntityDocsTotal(page.total);
        }
      })
      .catch(err => {
        if (!controller.signal.aborted) {
          setDocsError(err instanceof Error ? err.message : "Could not load documents.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setDocsLoading(false);
      });
    return () => controller.abort();
  }, [selectedDocsId]);

  async function loadMoreEntityDocs() {
    if (!selectedDocsId || docsLoading || docsLoadingMore || entityDocs.length >= entityDocsTotal) return;
    const seq = entityDocsSeqRef.current;
    const entityId = selectedDocsId;
    setDocsLoadingMore(true);
    try {
      const page = await fetchKgEntityDocuments(entityId, undefined, {
        limit: 50,
        offset: entityDocs.length,
      });
      if (seq !== entityDocsSeqRef.current) return;
      setEntityDocsTotal(page.total);
      setEntityDocs(prev => {
        const seen = new Set(prev.map(d => d.id));
        return [...prev, ...page.items.filter(d => !seen.has(d.id))];
      });
      setDocsError(null);
    } catch (err) {
      if (seq === entityDocsSeqRef.current) {
        setDocsError(err instanceof Error ? err.message : "Could not load documents.");
      }
    } finally {
      if (seq === entityDocsSeqRef.current) setDocsLoadingMore(false);
    }
  }

  // ---- Canvas sizing effect ----

  useEffect(() => {
    const el = canvasAreaRef.current;
    if (!el) return;
    // Width tracks the canvas area (so collapsing the Insights sub-nav widens the graph); height
    // fills the canvas WRAP - the space left in the column below the controls/chips - so the graph
    // uses the full column height (falls back to the viewport clamp before the wrap is measured).
    const measure = () => {
      setCanvasWidth(el.offsetWidth || 600);
      const layoutEl = kgLayoutRef.current;
      if (standalone || isFullscreen) {
        setLayoutHeight(undefined);
      } else if (layoutEl) {
        const top = layoutEl.getBoundingClientRect().top;
        setLayoutHeight(Math.max(360, Math.round(window.innerHeight - top - 12)));
      }
      const wrapH = canvasWrapRef.current?.offsetHeight ?? 0;
      setCanvasHeight(
        wrapH > 200
          ? wrapH
          : isFullscreen || standalone
            ? Math.max(360, (el.offsetHeight || window.innerHeight) - 120)
            : measuredCanvasHeight(),
      );
    };
    measure();
    let ob: ResizeObserver | undefined;
    if (typeof ResizeObserver !== "undefined") {
      ob = new ResizeObserver(measure);
      ob.observe(el);
      if (canvasWrapRef.current) ob.observe(canvasWrapRef.current);
      if (kgLayoutRef.current) ob.observe(kgLayoutRef.current);
    }
    // ResizeObserver on the area catches width changes; window resize catches viewport-height
    // changes that do not alter the area width.
    window.addEventListener("resize", measure);
    return () => {
      ob?.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [graphMode, isFullscreen, standalone, graphNodes.length > 0]);

  // ---- Data effects ----

  // Stats (mount only)
  useEffect(() => {
    const c = new AbortController();
    fetchKgStats(c.signal)
      .then(s => {
        setStats(s);
        setStatsError(null);
      })
      .catch(err => {
        if (c.signal.aborted) return;
        // Surface the real reason (status/message) - a bare "could not load stats" hid whether it
        // was auth, a restarting backend, or a server error.
        setStatsError(err instanceof Error ? `Could not load stats: ${err.message}` : "Could not load stats.");
      });
    return () => c.abort();
  }, []);

  // Search debounce
  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedSearch(searchInput), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  // Entity rail (re-runs on type filter or debounced search)
  useEffect(() => {
    const c = new AbortController();
    setRailLoading(true);
    setRailError(null);
    fetchKgNodes(
      {
        type: typeFilter || undefined,
        q: debouncedSearch.trim() || undefined,
        limit: 100,
        connected_only: !showIsolated,
      },
      c.signal,
    )
      .then(nodes => {
        const arr = Array.isArray(nodes) ? nodes : [];
        for (const n of arr) nbEntityRef.current.set(n.id, n);
        setEntityRail(arr);
        setRailLoading(false);
      })
      .catch(err => {
        if (c.signal.aborted) return;
        setRailError(err instanceof Error ? err.message : "Could not load entities.");
        setRailLoading(false);
      });
    return () => c.abort();
  }, [typeFilter, debouncedSearch, railNonce, showIsolated]);

  // ---- Neighborhood merge ----

  function applyMerge(nb: KgNeighborhood, newFocusId: string, req: number): void {
    if (reqRef.current !== req) return;

    const now = Date.now();

    // Upsert focus + neighbor nodes (never overwrite: addedAt keeps insertion order for pruning)
    const addEntity = (e: KgEntity) => {
      if (!nodeDataRef.current.has(e.id)) {
        nodeDataRef.current.set(e.id, {
          entityType: e.entity_type,
          label: entityDisplayName(e),
          addedAt: now,
        });
      }
    };
    addEntity(nb.focus);
    for (const n of nb.nodes) addEntity(n);
    nbEntityRef.current.set(nb.focus.id, nb.focus);
    for (const n of nb.nodes) nbEntityRef.current.set(n.id, n);

    // Upsert edges
    for (const edge of nb.edges) {
      if (!edgeDataRef.current.has(edge.id)) {
        edgeDataRef.current.set(edge.id, {
          srcId: edge.src_entity_id,
          dstId: edge.dst_entity_id,
          predicate: edge.predicate,
        });
      }
    }

    const totalBefore = nodeDataRef.current.size;

    // 200-node cap: prune lowest-degree/oldest, never prune the new focus
    if (nodeDataRef.current.size > MAX_NODES) {
      const degree = new Map<string, number>();
      for (const ed of edgeDataRef.current.values()) {
        degree.set(ed.srcId, (degree.get(ed.srcId) ?? 0) + 1);
        degree.set(ed.dstId, (degree.get(ed.dstId) ?? 0) + 1);
      }

      const prunable = [...nodeDataRef.current.entries()]
        // Never evict the new focus or a user-added root (would silently drop their anchor).
        .filter(([nid]) => nid !== newFocusId && !rootIdsRef.current.has(nid))
        .sort(([aId, aData], [bId, bData]) => {
          const da = degree.get(aId) ?? 0;
          const db = degree.get(bId) ?? 0;
          // Lowest degree first; within same degree, oldest first
          return da !== db ? da - db : aData.addedAt - bData.addedAt;
        });

      const toPrune = new Set(
        prunable.slice(0, nodeDataRef.current.size - MAX_NODES).map(([nid]) => nid),
      );
      for (const nid of toPrune) nodeDataRef.current.delete(nid);

      // Remove edges that now dangle
      for (const [eid, ed] of edgeDataRef.current) {
        if (!nodeDataRef.current.has(ed.srcId) || !nodeDataRef.current.has(ed.dstId)) {
          edgeDataRef.current.delete(eid);
        }
      }
    }

    // Build fresh arrays so the force engine detects changes (and preserves
    // positions for existing nodes by matching on id).
    const newNodes: GraphNode[] = [...nodeDataRef.current.entries()].map(([nid, data]) => ({
      id: nid,
      entityType: data.entityType,
      label: data.label,
      val: nid === newFocusId ? 8 : 5,
      color: typeColor(data.entityType),
      focus: nid === newFocusId,
      addedAt: data.addedAt,
    }));

    const newEdges: GraphLink[] = [...edgeDataRef.current.entries()]
      .filter(([, data]) => nodeDataRef.current.has(data.srcId) && nodeDataRef.current.has(data.dstId))
      .map(([eid, data]) => ({
        id: eid,
        source: data.srcId,
        target: data.dstId,
        predicate: data.predicate,
      }));

    setFocusId(newFocusId);
    setGraphNodes(newNodes);
    setGraphEdges(newEdges);
    setGraphTotal(totalBefore);
    setSelectedNode({ entity: nb.focus, edges: nb.edges });
    setFocusLoading(false);
  }

  // ---- Event handlers ----

  function loadNeighborhood(id: string): void {
    if (!id) return;
    setFocusId(id);
    setFlowSeedId(id);
    setFocusLoading(true);
    setFocusError(null);
    const req = ++reqRef.current;
    fetchKgNeighborhood(id, { edge_limit: 1200 })
      .then(nb => applyMerge(nb, id, req))
      .catch(err => {
        if (reqRef.current !== req) return;
        setFocusError(err instanceof Error ? err.message : "Could not load graph.");
        setFocusLoading(false);
      });
  }

  function handleFocus(entity: KgEntity): void {
    const label = entityDisplayName(entity);
    setFocusRoots(prev =>
      prev.some(r => r.id === entity.id) ? prev : [...prev, { id: entity.id, label }],
    );
    loadNeighborhood(entity.id);
  }

  // Pop-out deep-link: open straight onto a requested seed entity.
  const didInitialSeedRef = useRef(false);
  useEffect(() => {
    if (!didInitialSeedRef.current && initialSeedId) {
      didInitialSeedRef.current = true;
      setFlowSeedId(initialSeedId);
      loadNeighborhood(initialSeedId);
    }
  }, [initialSeedId]);

  function handleFlowSelectEntity(id: string): void {
    loadNeighborhood(id);
  }

  function toggleFullscreen(): void {
    const el = canvasAreaRef.current;
    if (document.fullscreenElement) {
      void document.exitFullscreen().catch(() => {});
    } else if (el?.requestFullscreen) {
      el.requestFullscreen().catch(() => {});
    }
  }

  function openKgWindow(): void {
    const params = new URLSearchParams({ mode: graphMode });
    const seed = (graphMode === "flow" ? (flowSeedId ?? focusId) : (focusId ?? flowSeedId)) ?? null;
    if (seed) params.set("seed", seed);
    const targetUrl = `${window.location.pathname}${window.location.search}#/kg-window?${params.toString()}`;
    // Open about:blank synchronously inside the click gesture: it is same-origin, so sessionStorage
    // (JWT + user) can be copied before navigating. This survives implicit noopener on _blank links.
    const w = window.open("about:blank", "_blank");
    if (!w) return;
    try {
      const t = window.sessionStorage.getItem("doktok.session.token");
      const u = window.sessionStorage.getItem("doktok.session.user");
      if (t) w.sessionStorage.setItem("doktok.session.token", t);
      if (u) w.sessionStorage.setItem("doktok.session.user", u);
    } catch {
      /* storage unavailable: session may not carry over */
    }
    w.location.href = targetUrl;
    w.focus();
  }

  /** Rebuild the graph arrays from the current refs, marking `focus` as the focused node. */
  function rebuildFromRefs(focus: string | null): void {
    setGraphNodes(
      [...nodeDataRef.current.entries()].map(([nid, data]) => ({
        id: nid,
        entityType: data.entityType,
        label: data.label,
        val: nid === focus ? 8 : 5,
        color: typeColor(data.entityType),
        focus: nid === focus,
        addedAt: data.addedAt,
      })),
    );
    setGraphEdges(
      [...edgeDataRef.current.entries()]
        .filter(([, data]) => nodeDataRef.current.has(data.srcId) && nodeDataRef.current.has(data.dstId))
        .map(([eid, data]) => ({
          id: eid,
          source: data.srcId,
          target: data.dstId,
          predicate: data.predicate,
        })),
    );
  }

  /** ○ chip: re-focus (and highlight) an already-added entity. */
  function focusChip(id: string): void {
    loadNeighborhood(id);
  }

  /** × chip: remove an added entity's node + its edges from the graph, pruning orphaned neighbors. */
  function removeChip(id: string): void {
    const remainingRoots = focusRoots.filter(r => r.id !== id);
    // Drop the removed node + its edges.
    nodeDataRef.current.delete(id);
    for (const [eid, ed] of [...edgeDataRef.current.entries()]) {
      if (ed.srcId === id || ed.dstId === id) edgeDataRef.current.delete(eid);
    }
    // Keep only what is still REACHABLE from a remaining root (BFS). A plain "no-edges" prune
    // leaves floating clusters of the removed node's neighbors that link to each other; reachability
    // removes them. With no roots left, the canvas clears entirely.
    const keep = new Set<string>();
    if (remainingRoots.length > 0) {
      const adjacent = new Map<string, string[]>();
      const push = (a: string, b: string) => {
        if (!adjacent.has(a)) adjacent.set(a, []);
        adjacent.get(a)!.push(b);
      };
      for (const ed of edgeDataRef.current.values()) {
        push(ed.srcId, ed.dstId);
        push(ed.dstId, ed.srcId);
      }
      const queue = remainingRoots.map(r => r.id).filter(rid => nodeDataRef.current.has(rid));
      for (const rid of queue) keep.add(rid);
      while (queue.length) {
        const current = queue.shift()!;
        for (const nb of adjacent.get(current) ?? []) {
          if (!keep.has(nb) && nodeDataRef.current.has(nb)) {
            keep.add(nb);
            queue.push(nb);
          }
        }
      }
    }
    for (const nid of [...nodeDataRef.current.keys()]) {
      if (!keep.has(nid)) nodeDataRef.current.delete(nid);
    }
    for (const [eid, ed] of [...edgeDataRef.current.entries()]) {
      if (!nodeDataRef.current.has(ed.srcId) || !nodeDataRef.current.has(ed.dstId)) {
        edgeDataRef.current.delete(eid);
      }
    }
    setFocusRoots(remainingRoots);
    setGraphTotal(nodeDataRef.current.size);
    const keepFocus = focusId !== id && focusId !== null && nodeDataRef.current.has(focusId);
    if (!keepFocus) {
      setFocusId(null);
      setSelectedNode(null);
    }
    rebuildFromRefs(keepFocus ? focusId : null);
  }

  function handleNodeClick(node: NodeObject): void {
    const id = String(node.id ?? "");
    if (!id) return;

    // Double-click a node -> center on it and zoom to the Read/Inspect range (k~2.5).
    // (This react-force-graph version has no dblclick prop, so we time consecutive clicks.)
    const now = Date.now();
    const last = lastNodeClickRef.current;
    if (last.id === id && now - last.t < DOUBLE_CLICK_MS) {
      lastNodeClickRef.current = { id: "", t: 0 };
      const nn = node as unknown as { x?: number; y?: number };
      const dur = reduced ? 0 : 400;
      if (typeof nn.x === "number" && typeof nn.y === "number") {
        graphRef.current?.centerAt(nn.x, nn.y, dur);
      }
      graphRef.current?.zoom(2.5, dur);
      return;
    }
    lastNodeClickRef.current = { id, t: now };

    loadNeighborhood(id);
  }

  function handleBackgroundClick(): void {
    // Double-click empty space -> fit the whole graph to the viewport.
    const now = Date.now();
    if (now - lastBgClickRef.current < DOUBLE_CLICK_MS) {
      lastBgClickRef.current = 0;
      graphRef.current?.zoomToFit(reduced ? 0 : 400, 40);
      return;
    }
    lastBgClickRef.current = now;
  }

  function handleZoom(transform: { k: number; x: number; y: number }): void {
    // Never store this in React state — it fires on every zoom/pan frame. The draw loop reads it.
    transformRef.current = transform;
    tierRef.current = tierFor(transform.k, tierRef.current);
  }

  // Distinct 1-hop neighbors of the selected entity (excluding neighbor-to-neighbor cross edges and
  // self loops), deduplicated with predicates and labels resolved even for pruned canvas nodes.
  const neighborSummaries = useMemo(() => {
    if (!selectedNode) return [];
    const selfId = selectedNode.entity.id;
    const byId = new Map<
      string,
      { id: string; label: string; entityType: string; predicates: string[]; evidence: number }
    >();
    for (const edge of selectedNode.edges) {
      let otherId: string | null = null;
      if (edge.src_entity_id === selfId && edge.dst_entity_id !== selfId) otherId = edge.dst_entity_id;
      else if (edge.dst_entity_id === selfId && edge.src_entity_id !== selfId) otherId = edge.src_entity_id;
      if (!otherId) continue;
      let item = byId.get(otherId);
      if (!item) {
        const ent = nbEntityRef.current.get(otherId);
        item = {
          id: otherId,
          label: ent ? entityDisplayName(ent) : nodeLabel(otherId),
          entityType: ent?.entity_type ?? "",
          predicates: [],
          evidence: 0,
        };
        byId.set(otherId, item);
      }
      if (!item.predicates.includes(edge.predicate)) item.predicates.push(edge.predicate);
      item.evidence += edge.evidence_count ?? 0;
    }
    return [...byId.values()].sort((a, b) => b.evidence - a.evidence || a.label.localeCompare(b.label));
  }, [selectedNode, graphNodes]);

  useEffect(() => {
    if (!isPhone) setPhoneSheet(null);
  }, [isPhone]);

  useEffect(() => {
    if (!phoneSheet) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPhoneSheet(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [phoneSheet]);

  const checkedRailEntities = [...mergeCheckedIds].map(id => mergeEntityMapRef.current.get(id) ?? entityRail.find(e => e.id === id)).filter((e): e is KgEntity => Boolean(e));

  function toggleMergeChecked(id: string): void {
    const ent = entityRail.find(e => e.id === id) ?? nbEntityRef.current.get(id);
    if (ent) mergeEntityMapRef.current.set(id, ent);
    setMergeCheckedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
        mergeEntityMapRef.current.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  async function handleRailUniteCompleted(info: UniteCompletedInfo): Promise<void> {
    const { result: res, items, survivorId, finalName } = info;
    const others = items.map(i => i.id).filter(id => id !== survivorId);
    const newLabel =
      res.canonical.display_name || finalName || res.canonical.normalized_value;

    // Update survivor label and drop merged-away alias nodes from the canvas.
    for (const aid of others) {
      nodeDataRef.current.delete(aid);
      for (const [eid, ed] of [...edgeDataRef.current.entries()]) {
        if (ed.srcId === aid || ed.dstId === aid) edgeDataRef.current.delete(eid);
      }
    }
    const existingSurv = nodeDataRef.current.get(survivorId);
    if (existingSurv) {
      nodeDataRef.current.set(survivorId, { ...existingSurv, label: newLabel });
    }
    setFocusRoots(prev => {
      const filtered = prev.filter(r => !others.includes(r.id));
      if (filtered.some(r => r.id === survivorId)) {
        return filtered.map(r => (r.id === survivorId ? { ...r, label: newLabel } : r));
      }
      return [...filtered, { id: survivorId, label: newLabel }];
    });
    rebuildFromRefs(survivorId);
    loadNeighborhood(survivorId);

    setMergeCheckedIds(new Set());
    mergeEntityMapRef.current.clear();
    setMergeModalItems(null);
    setRailNonce(n => n + 1);
    void fetchKgStats()
      .then(s => setStats(s))
      .catch(() => {});

    setRailUndo({
      message: `United ${items.length} records into “${newLabel}”.`,
      aliasIds: others,
      canonicalId: survivorId,
      prevDisplayName:
        items.find(i => i.id === survivorId)?.prevDisplayName ?? null,
      rename: Boolean(finalName.trim()),
    });
  }

  async function handleRailUndo(): Promise<void> {
    if (!railUndo || railUndoBusy) return;
    setRailUndoBusy(true);
    try {
      for (const aid of railUndo.aliasIds) {
        try {
          await splitEntity(aid);
        } catch {
          // Already split - continue restoring the rest.
        }
      }
      if (railUndo.rename) {
        try {
          await renameEntity(railUndo.canonicalId, railUndo.prevDisplayName ?? "");
        } catch {
          // Best-effort name restore; structure already unmerged.
        }
      }
      setRailUndo(null);
      setRailNonce(n => n + 1);
      void fetchKgStats()
        .then(s => setStats(s))
        .catch(() => {});
      nodeDataRef.current.clear();
      edgeDataRef.current.clear();
      setGraphNodes([]);
      setGraphEdges([]);
      loadNeighborhood(railUndo.canonicalId);
    } finally {
      setRailUndoBusy(false);
    }
  }

  function persistRailWidth(px: number): void {
    setRailWidth(px);
    saveJSON(KG_RAIL_WIDTH_KEY, px);
  }

  function startRailResize(e: ReactPointerEvent<HTMLDivElement>): void {
    e.preventDefault();
    const startX = e.clientX;
    const startW = railWidth;
    const measuredW = kgLayoutRef.current?.clientWidth ?? 0;
    const containerW = measuredW > 0 ? measuredW : 1200;
    const maxW = Math.max(KG_RAIL_MIN_W, Math.min(KG_RAIL_MAX_W, containerW * 0.45));
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: PointerEvent) => {
      setRailWidth(clampRailWidth(startW + (ev.clientX - startX), maxW));
    };
    const onUp = (ev: PointerEvent) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      persistRailWidth(clampRailWidth(startW + (ev.clientX - startX), maxW));
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }

  function handleRailResizerKeyDown(e: ReactKeyboardEvent<HTMLDivElement>): void {
    const measuredW = kgLayoutRef.current?.clientWidth ?? 0;
    const containerW = measuredW > 0 ? measuredW : 1200;
    const maxW = Math.max(KG_RAIL_MIN_W, Math.min(KG_RAIL_MAX_W, containerW * 0.45));
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      persistRailWidth(clampRailWidth(railWidth - 20, maxW));
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      persistRailWidth(clampRailWidth(railWidth + 20, maxW));
    } else if (e.key === "Home") {
      e.preventDefault();
      persistRailWidth(KG_RAIL_MIN_W);
    } else if (e.key === "End") {
      e.preventDefault();
      persistRailWidth(maxW);
    } else if (e.key === "Enter") {
      e.preventDefault();
      persistRailWidth(KG_RAIL_DEFAULT_W);
    }
  }

  function handleReset(): void {
    nbEntityRef.current.clear();
    nodeDataRef.current.clear();
    edgeDataRef.current.clear();
    setGraphNodes([]);
    setGraphEdges([]);
    setGraphTotal(0);
    setFocusId(null);
    setFocusRoots([]);
    setSelectedNode(null);
    setFocusError(null);
    setSpread(SPREAD_DEFAULT); // also releases any drag-pinned nodes (graph is rebuilt fresh)
  }

  // ---- Split / rename / decompose handlers ----

  function handleSplitRequest(entityId: string): void {
    setSplitConfirmId(entityId);
    setSplitError(null);
  }

  function handleSplitCancel(): void {
    setSplitConfirmId(null);
    setSplitError(null);
  }

  async function handleSplitConfirm(): Promise<void> {
    if (!splitConfirmId) return;
    setSplitPending(true);
    setSplitError(null);
    try {
      await splitEntity(splitConfirmId);
      setSplitConfirmId(null);
    } catch (err) {
      setSplitError(err instanceof Error ? err.message : "Split failed.");
    } finally {
      setSplitPending(false);
    }
  }

  function openRename(): void {
    if (!selectedNode) return;
    setRenameValue(entityDisplayName(selectedNode.entity));
    setRenameOpen(true);
  }

  async function handleRename(): Promise<void> {
    if (!selectedNode) return;
    setRenamePending(true);
    try {
      const updated = await renameEntity(selectedNode.entity.id, renameValue);
      setSelectedNode({ entity: updated, edges: selectedNode.edges });
      const label = entityDisplayName(updated);
      // Update the on-canvas label in place (loadNeighborhood won't overwrite an existing node).
      const nd = nodeDataRef.current.get(updated.id);
      if (nd) nodeDataRef.current.set(updated.id, { ...nd, label });
      setGraphNodes(prev => prev.map(n => (n.id === updated.id ? { ...n, label } : n)));
      setMergeMsg({ text: `Renamed to "${label}".`, isError: false });
      setTimeout(() => setMergeMsg(null), 3000);
      setRenameOpen(false);
    } catch (err) {
      setMergeMsg({
        text: err instanceof Error ? err.message : "Rename failed.",
        isError: true,
      });
      setTimeout(() => setMergeMsg(null), 4000);
    } finally {
      setRenamePending(false);
    }
  }

  function openSplit(): void {
    if (!selectedNode) return;
    // Pre-fill by peeling a trailing number off the source ("Muenchen 222" -> A=Muenchen, B=222).
    const src = selectedNode.entity.normalized_value;
    const m = src.match(/^(.*?)[\s,]+(\d[\d\s-]*)$/);
    if (m) {
      setSplitA(m[1].trim());
      setSplitB(m[2].trim());
      setSplitBType("POSTAL_CODE");
      setSplitPredicate("HAS_POSTAL_CODE");
    } else {
      setSplitA(src);
      setSplitB("");
      setSplitBType(selectedNode.entity.entity_type);
      setSplitPredicate("RELATED_TO");
    }
    setSplitOpen(true);
  }

  async function handleDecompose(): Promise<void> {
    if (!selectedNode || !splitA.trim() || !splitB.trim()) return;
    setSplitDecomposePending(true);
    try {
      const partA = await decomposeEntity(
        selectedNode.entity.id,
        { value: splitA.trim(), entity_type: selectedNode.entity.entity_type },
        { value: splitB.trim(), entity_type: splitBType },
        splitPredicate.trim() || "RELATED_TO",
      );
      setMergeMsg({
        text: `Split into "${splitA.trim()}" + "${splitB.trim()}".`,
        isError: false,
      });
      setTimeout(() => setMergeMsg(null), 3000);
      setSplitOpen(false);
      loadNeighborhood(partA.id); // focus part A (which absorbed the source's documents/edges)
    } catch (err) {
      setMergeMsg({
        text: err instanceof Error ? err.message : "Split failed.",
        isError: true,
      });
      setTimeout(() => setMergeMsg(null), 4000);
    } finally {
      setSplitDecomposePending(false);
    }
  }

  // ---- Canvas callbacks ----

  /**
   * Compute the graph-space viewport rectangle from the latest onZoom transform + canvas size.
   * react-force-graph centers graph (0,0) at the canvas center; screen = center + (graph)*k + pan.
   * Inverting: graph = (screen - center - pan) / k. Returns null before the first zoom event.
   */
  function viewportRect(globalScale: number): { minX: number; maxX: number; minY: number; maxY: number } {
    const { x: panX, y: panY } = transformRef.current;
    const k = globalScale || transformRef.current.k || 1;
    const halfW = canvasWidth / 2;
    const halfH = canvasHeight / 2;
    // A margin so labels for nodes just off-screen still appear as you pan toward them.
    const margin = 60 / k;
    const cx = (0 - panX) / k; // graph-x at screen center
    const cy = (0 - panY) / k;
    return {
      minX: cx - halfW / k - margin,
      maxX: cx + halfW / k + margin,
      minY: cy - halfH / k - margin,
      maxY: cy + halfH / k + margin,
    };
  }

  /**
   * Resolve the set of node ids to label for the CURRENT LOD tier, viewport-culled for the
   * Read/Inspect tiers and cached so we do not re-rank on every animation frame.
   */
  function labeledIdsForDraw(globalScale: number): Set<string> {
    const tier = tierRef.current;
    const budget = labelBudgetForTier(tier);
    if (budget === 0) return new Set();

    // Orient tier: global top-8 (no viewport dependence) -> cache key is just the tier + counts.
    if (tier === "orient") {
      const key = `orient:${graphNodes.length}:${graphEdges.length}`;
      const cache = labelCacheRef.current;
      if (cache.tier === tier && cache.key === key) return cache.ids;
      const ids = pickLabeledNodeIds(graphNodes, graphEdges, budget);
      labelCacheRef.current = { tier, key, ids };
      return ids;
    }

    // Read/Inspect: viewport-culled budget. Quantize the viewport into a coarse key so panning a
    // few pixels reuses the cache but a real pan/zoom recomputes.
    const vr = viewportRect(globalScale);
    const q = (v: number) => Math.round(v / 40);
    const key = `${tier}:${q(vr.minX)}:${q(vr.maxX)}:${q(vr.minY)}:${q(vr.maxY)}:${graphNodes.length}`;
    const cache = labelCacheRef.current;
    if (cache.tier === tier && cache.key === key) return cache.ids;
    const inView = (nn: GraphNode): boolean => {
      const p = nn as unknown as { x?: number; y?: number };
      if (typeof p.x !== "number" || typeof p.y !== "number") return true; // pre-sim: don't cull
      return p.x >= vr.minX && p.x <= vr.maxX && p.y >= vr.minY && p.y <= vr.maxY;
    };
    const ids = pickLabeledNodeIds(graphNodes, graphEdges, budget, inView);
    labelCacheRef.current = { tier, key, ids };
    return ids;
  }

  /**
   * Plan collision-free label boxes once per frame in priority order:
   * selected/hovered/focus -> their 1-hop neighbors -> roots -> degree-ranked tier labels.
   * Each label tries right / left / above / below and is skipped rather than overlapping an
   * already-placed label or another node's circle.
   */
  function planLabelsForFrame(ctx: CanvasRenderingContext2D, globalScale: number): void {
    linkLabelBoxesRef.current = [];
    linkLabelCountRef.current = 0;
    const plan = new Map<string, LabelBoxPlan>();
    labelPlanRef.current = plan;
    const gAny = graphRef.current as unknown as
      | { graphData?: () => { nodes: NodeObject[]; links: LinkObject[] } }
      | undefined;
    const data = gAny?.graphData?.();
    const rawNodes = (data?.nodes ?? graphNodes) as unknown as Array<
      GraphNode & { x?: number; y?: number }
    >;
    const rawLinks = (data?.links ?? graphEdges) as unknown as LinkObject[];
    if (rawNodes.length === 0) return;

    const k = globalScale || 1;
    const nodeMap = new Map(rawNodes.map(n => [String(n.id), n]));
    const neighborsOf = new Map<string, Set<string>>();
    for (const l of rawLinks) {
      const s = resolveEndpointId(l, "source");
      const t = resolveEndpointId(l, "target");
      if (!s || !t) continue;
      if (!neighborsOf.has(s)) neighborsOf.set(s, new Set());
      if (!neighborsOf.has(t)) neighborsOf.set(t, new Set());
      neighborsOf.get(s)!.add(t);
      neighborsOf.get(t)!.add(s);
    }

    const selId = selectedIdRef.current;
    const hoverId = hoverRef.current.active ? hoverRef.current.id : null;
    const focusNid = focusNodeIdRef.current ?? rawNodes.find(n => n.focus)?.id ?? null;
    const anchor = hoverId ?? selId;

    const ordered: string[] = [];
    const seen = new Set<string>();
    const push = (id: string | null | undefined) => {
      if (id && !seen.has(id) && nodeMap.has(id)) {
        seen.add(id);
        ordered.push(id);
      }
    };
    push(anchor);
    push(selId);
    push(focusNid);
    if (anchor) {
      for (const nb of neighborsOf.get(anchor) ?? []) {
        if (!isFaded(nb)) push(nb);
      }
    }
    if (selId && selId !== anchor) {
      for (const nb of neighborsOf.get(selId) ?? []) push(nb);
    }
    for (const n of rawNodes) if (rootIdsRef.current.has(String(n.id))) push(String(n.id));

    const tier = tierRef.current;
    const extraBudget = tier === "overview" ? 0 : tier === "orient" ? 22 : tier === "read" ? 40 : 80;
    const degreeLabeled = labeledIdsForDraw(globalScale);
    let extraCount = 0;
    for (const n of rawNodes) {
      if (extraCount >= extraBudget) break;
      const id = String(n.id);
      if (!degreeLabeled.has(id) || seen.has(id)) continue;
      if (isFaded(id)) continue;
      seen.add(id);
      ordered.push(id);
      extraCount++;
    }

    const fontSize = LABEL_SCREEN_PX / k;
    ctx.font = `600 ${fontSize}px sans-serif`;
    const padX = 4 / k;
    const boxH = fontSize + 4 / k;
    const nodeObstacles = rawNodes
      .filter(n => typeof n.x === "number" && typeof n.y === "number" && nodeVisible(n))
      .map(n => ({
        id: String(n.id),
        x: n.x as number,
        y: n.y as number,
        r: Math.sqrt(Math.max(0, n.val ?? 5)) * 2 + 1.5 / k,
      }));
    nodeCirclesRef.current = nodeObstacles;

    const placed: ScreenRect[] = [];
    // Visible graph-space x bounds (excluding the off-screen margin in viewportRect) to keep labels readable.
    const kNow = globalScale || transformRef.current.k || 1;
    const panXNow = transformRef.current.x;
    const cxNow = -panXNow / kNow;
    const halfVisX = canvasWidth / 2 / kNow;
    const visMinX = cxNow - halfVisX + 6 / kNow;
    const visMaxX = cxNow + halfVisX - 6 / kNow;
    for (const id of ordered) {
      const n = nodeMap.get(id);
      if (!n || !nodeVisible(n)) continue;
      if (typeof n.x !== "number" || typeof n.y !== "number") continue;
      const nx = n.x;
      const ny = n.y;
      const r = Math.sqrt(Math.max(0, n.val ?? 5)) * 2;
      const text = n.label.length > 70 ? `${n.label.slice(0, 69)}…` : n.label;
      const boxW = ctx.measureText(text).width + padX * 2;
      const off = r + 6 / k;
      const candidates: ScreenRect[] = [
        { x0: nx + off, y0: ny - boxH / 2, x1: nx + off + boxW, y1: ny + boxH / 2 },
        { x0: nx - off - boxW, y0: ny - boxH / 2, x1: nx - off, y1: ny + boxH / 2 },
        { x0: nx - boxW / 2, y0: ny + off, x1: nx + boxW / 2, y1: ny + off + boxH },
        { x0: nx - boxW / 2, y0: ny - off - boxH, x1: nx + boxW / 2, y1: ny - off },
      ];
      for (const rawC of candidates) {
        let dx = 0;
        if (rawC.x0 < visMinX) dx = visMinX - rawC.x0;
        if (rawC.x1 + dx > visMaxX) dx = Math.max(visMinX - rawC.x0, visMaxX - rawC.x1);
        const c: ScreenRect = { x0: rawC.x0 + dx, y0: rawC.y0, x1: rawC.x1 + dx, y1: rawC.y1 };
        const hitsLabel = placed.some(p => rectsOverlap(p, c));
        if (hitsLabel) continue;
        const hitsNode = nodeObstacles.some(
          o => o.id !== id && rectHitsCircle(c, o.x, o.y, o.r),
        );
        if (hitsNode) continue;
        placed.push(c);
        plan.set(id, {
          x: c.x0,
          y: c.y0,
          w: c.x1 - c.x0,
          h: c.y1 - c.y0,
          tx: c.x0 + padX,
          ty: (c.y0 + c.y1) / 2,
          selected: id === selId,
        });
        break;
      }
    }
  }

  function nodeCanvasObject(
    node: NodeObject,
    ctx: CanvasRenderingContext2D,
    globalScale: number,
  ): void {
    const n = node as unknown as GraphNode & { x: number; y: number };
    const { ink, haloBg, rootRing } = canvasColors();
    const r = Math.sqrt(Math.max(0, n.val ?? 5)) * 2;
    const isRoot = rootIdsRef.current.has(n.id);
    const isSel = n.id === selectedIdRef.current;
    const k = globalScale || 1;

    ctx.save();
    if (isFaded(n.id)) ctx.globalAlpha = isRoot || isSel ? 0.4 : 0.15;

    // Focus halo (soft blue glow = centre of the loaded neighborhood)
    if (n.focus) {
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 7, 0, 2 * Math.PI);
      ctx.fillStyle = "rgba(110, 168, 254, 0.18)";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 5, 0, 2 * Math.PI);
      ctx.strokeStyle = "#6ea8fe";
      ctx.lineWidth = 1.5 / k;
      ctx.stroke();
    }

    // Clean colored node circle (no giant letter inside — type moves to a small rim chip).
    ctx.beginPath();
    ctx.arc(n.x, n.y, r, 0, 2 * Math.PI);
    ctx.fillStyle = n.color ?? "#555";
    ctx.fill();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.25)";
    ctx.lineWidth = 1 / k;
    ctx.stroke();

    // Root ring (offset RED) = "an entity you added".
    if (isRoot) {
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 3, 0, 2 * Math.PI);
      ctx.strokeStyle = haloBg;
      ctx.lineWidth = 3.5 / k;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 3, 0, 2 * Math.PI);
      ctx.strokeStyle = rootRing;
      ctx.lineWidth = 2 / k;
      ctx.stroke();
    }

    // Selection ring (thick, hugging, with a knockout gap) = "inspecting this one".
    if (isSel) {
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 1.6, 0, 2 * Math.PI);
      ctx.strokeStyle = haloBg;
      ctx.lineWidth = 4 / k;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 1.6, 0, 2 * Math.PI);
      ctx.strokeStyle = ink;
      ctx.lineWidth = 2 / k;
      ctx.stroke();
    }

    // Small type badge chip on the top-right rim (constant on-screen size).
    const br = 5.4 / k;
    const bx = n.x + (r + br * 0.5) * 0.72;
    const by = n.y - (r + br * 0.5) * 0.72;
    const badgeBg = document.documentElement.getAttribute("data-theme") === "light" ? "#ffffff" : "#161b22";
    ctx.beginPath();
    ctx.arc(bx, by, br, 0, 2 * Math.PI);
    ctx.fillStyle = badgeBg;
    ctx.fill();
    ctx.strokeStyle = n.color ?? "#555";
    ctx.lineWidth = 1.2 / k;
    ctx.stroke();
    ctx.font = `700 ${6.8 / k}px sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = ink;
    ctx.fillText(typeMeta(n.entityType).badge, bx, by + 0.2 / k);

    // Collision-free halo label pill (planned pre-frame in priority order).
    const lb = labelPlanRef.current.get(n.id);
    if (lb) {
      const fontSize = LABEL_SCREEN_PX / k;
      ctx.font = `600 ${fontSize}px sans-serif`;
      ctx.fillStyle = haloBg;
      ctx.fillRect(lb.x, lb.y, lb.w, lb.h);
      if (lb.selected) {
        ctx.strokeStyle = "rgba(90, 160, 230, 0.65)";
        ctx.lineWidth = 1 / k;
        ctx.strokeRect(lb.x, lb.y, lb.w, lb.h);
      }
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillStyle = ink;
      ctx.fillText(n.label.length > 70 ? `${n.label.slice(0, 69)}…` : n.label, lb.tx, lb.ty);
    }

    // Selection ripple (topmost, transient).
    const anim = selectAnimRef.current;
    if (anim && anim.id === n.id) {
      const p = Math.min(1, (performance.now() - anim.start) / SELECT_RIPPLE_MS);
      const eased = 1 - (1 - p) ** 3;
      ctx.beginPath();
      ctx.arc(n.x, n.y, r + 1.6 + eased * (10 - 1.6), 0, 2 * Math.PI);
      ctx.globalAlpha = 0.9 * (1 - p);
      ctx.strokeStyle = ink;
      ctx.lineWidth = 2 / k;
      ctx.stroke();
    }
    ctx.restore();
  }

  function linkCanvasObject(
    link: LinkObject,
    ctx: CanvasRenderingContext2D,
    globalScale: number,
  ): void {
    const l = link as unknown as {
      source: ({ x?: number; y?: number; id?: string } | string);
      target: ({ x?: number; y?: number; id?: string } | string);
      predicate: string;
    };
    if (typeof l.source !== "object" || typeof l.target !== "object") return;

    const sid = resolveEndpointId(link, "source");
    const tid = resolveEndpointId(link, "target");
    const k = globalScale || 1;
    // Spotlight: predicates appear on edges incident to hovered node, else selected node, else focus.
    const anchor = hoverRef.current.active
      ? hoverRef.current.id
      : (selectedIdRef.current ?? focusNodeIdRef.current);
    if (!anchor || (sid !== anchor && tid !== anchor)) return;
    if (linkLabelCountRef.current >= 8) return;

    const sx = l.source.x ?? 0;
    const sy = l.source.y ?? 0;
    const tx = l.target.x ?? 0;
    const ty = l.target.y ?? 0;
    const mx = (sx + tx) / 2;
    const my = (sy + ty) / 2;

    const fontSize = (LABEL_SCREEN_PX - 2) / k;
    ctx.font = `600 ${fontSize}px sans-serif`;
    const tw = ctx.measureText(l.predicate).width;
    const padX = 4 / k;
    const boxH = fontSize + 3 / k;
    const box: ScreenRect = {
      x0: mx - tw / 2 - padX,
      y0: my - boxH / 2,
      x1: mx + tw / 2 + padX,
      y1: my + boxH / 2,
    };
    if (linkLabelBoxesRef.current.some(b => rectsOverlap(b, box))) return;
    // Avoid covering planned node labels.
    for (const lb of labelPlanRef.current.values()) {
      if (rectsOverlap(box, { x0: lb.x, y0: lb.y, x1: lb.x + lb.w, y1: lb.y + lb.h })) return;
    }
    for (const c of nodeCirclesRef.current) {
      if (c.id !== sid && c.id !== tid && rectHitsCircle(box, c.x, c.y, c.r)) return;
    }
    linkLabelBoxesRef.current.push(box);
    linkLabelCountRef.current++;

    ctx.save();
    ctx.fillStyle = canvasColors().haloBg;
    ctx.fillRect(box.x0, box.y0, box.x1 - box.x0, box.y1 - box.y0);
    ctx.font = `600 ${fontSize}px sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = "#5aa0e6";
    ctx.fillText(l.predicate, mx, my);
    ctx.restore();
  }

  function linkColor(link: LinkObject): string {
    const base = canvasColors().link;
    const sid = resolveEndpointId(link, "source");
    const tid = resolveEndpointId(link, "target");
    if (hoverRef.current.active) {
      const touchesHover = sid === hoverRef.current.id || tid === hoverRef.current.id;
      return touchesHover ? "#5aa0e6" : "rgba(140, 140, 140, 0.07)";
    }
    if (selectedIdRef.current && (sid === selectedIdRef.current || tid === selectedIdRef.current)) {
      return "#5aa0e6";
    }
    return base;
  }

  function linkWidth(link: LinkObject): number {
    const sid = resolveEndpointId(link, "source");
    const tid = resolveEndpointId(link, "target");
    if (hoverRef.current.active) {
      return sid === hoverRef.current.id || tid === hoverRef.current.id ? 1.9 : 1;
    }
    if (selectedIdRef.current) {
      return sid === selectedIdRef.current || tid === selectedIdRef.current ? 1.7 : 1;
    }
    return 1;
  }

  // ---- Detail rail helpers ----

  function nodeLabel(id: string): string {
    const data = nodeDataRef.current.get(id);
    if (data) return data.label;
    return `${id.slice(0, 12)}...`;
  }

  function renderEntityRailBody() {
    return (
      <>
        <div className="kg-rail-scroll">
          <div className="kg-type-chips" role="group" aria-label="Filter by entity type">
            <button
              type="button"
              className={`kg-type-chip${typeFilter === "" ? " active" : ""}`}
              aria-pressed={typeFilter === ""}
              onClick={() => setTypeFilter("")}
            >
              All
            </button>
            {KG_TYPE_ORDER.map(type => {
              const m = typeMeta(type);
              return (
                <button
                  key={type}
                  type="button"
                  className={`kg-type-chip${typeFilter === type ? " active" : ""}`}
                  aria-pressed={typeFilter === type}
                  aria-label={m.label}
                  onClick={() => setTypeFilter(type)}
                  style={typeFilter === type ? { borderColor: typeColor(type) } : undefined}
                >
                  {m.badge}
                </button>
              );
            })}
          </div>
  
          <input
            type="search"
            className="kg-search"
            placeholder="Search entity..."
            aria-label="Search entities by name"
            value={searchInput}
            onChange={e => setSearchInput(e.target.value)}
          />
          <label className="kg-show-isolated-toggle">
            <input
              type="checkbox"
              aria-label="Show isolated entities"
              checked={showIsolated}
              onChange={e => {
                const v = e.target.checked;
                setShowIsolated(v);
                saveJSON(KG_SHOW_ISOLATED_KEY, v);
              }}
            />
            <span>Show isolated</span>
          </label>
  
          <div aria-live="polite" aria-busy={railLoading}>
            {railLoading ? (
              <p role="status" className="kg-status muted">
                Loading...
              </p>
            ) : railError ? (
              <p role="alert" className="kg-status status-error">
                {railError}
              </p>
            ) : entityRail.length === 0 ? (
              <p className="kg-status muted">No entities found.</p>
            ) : (
              <ul className="kg-entity-list" aria-label="Entities">
                {entityRail.map(entity => (
                  <li key={entity.id} className="kg-entity-li-row" title={entityDisplayName(entity)}>
                    <input
                      type="checkbox"
                      className="kg-rail-merge-check"
                      checked={mergeCheckedIds.has(entity.id)}
                      aria-label={`Select ${entityDisplayName(entity)} to merge`}
                      title={`Select ${entityDisplayName(entity)} to merge into one`}
                      onChange={() => toggleMergeChecked(entity.id)}
                    />
                    <button
                      type="button"
                      className={`kg-entity-item${focusId === entity.id ? " active" : ""}`}
                      aria-current={focusId === entity.id ? "true" : undefined}
                      onClick={() => { handleFocus(entity); if (isPhone) setPhoneSheet(null); }}
                    >
                      <span
                        className="kg-type-dot"
                        aria-hidden="true"
                        style={{ background: typeColor(entity.entity_type) }}
                      />
                      <span className="kg-entity-label">{entityDisplayName(entity)}</span>
                      <span className="kg-entity-type muted" aria-hidden="true">
                        {typeMeta(entity.entity_type).badge}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
        {checkedRailEntities.length > 0 && (
          <div className="kg-rail-merge-bar" role="region" aria-label="Selected entities to merge">
            <span className="kg-rail-merge-count">
              <strong>{checkedRailEntities.length}</strong> selected
            </span>
            {new Set(checkedRailEntities.map(e => e.entity_type)).size > 1 && (
              <span className="kg-rail-mixed-warn">
                Mixed types only — select just one type (e.g. G for places, Z for postal codes).
              </span>
            )}
            <div className="kg-rail-merge-actions">
              <button
                type="button"
                className="kg-ctrl-btn"
                onClick={() => { setMergeCheckedIds(new Set()); mergeEntityMapRef.current.clear(); }}
              >
                Clear
              </button>
              <button
                type="button"
                className="kg-rail-unite-btn"
                disabled={
                  checkedRailEntities.length < 2 ||
                  new Set(checkedRailEntities.map(e => e.entity_type)).size > 1
                }
                title={
                  new Set(checkedRailEntities.map(e => e.entity_type)).size > 1
                    ? "Unite works within one entity type only"
                    : undefined
                }
                onClick={() => {
                  if (isPhone) setPhoneSheet(null);
                  setMergeModalItems(
                    checkedRailEntities.map(e => ({
                      id: e.id,
                      label: entityDisplayName(e),
                      value: e.normalized_value,
                      type: e.entity_type,
                      prevDisplayName: e.display_name ?? null,
                    })),
                  );
                }}
              >
                Unite {checkedRailEntities.length} into one
              </button>
            </div>
          </div>
        )}

      </>
    );
  }

  function renderDetailBody() {
    return (
      <>
        {!selectedNode ? (
          <p className="kg-status muted">Select an entity to see details.</p>
        ) : (
          <div className="kg-detail-content">
            <div className="kg-detail-head">
              <span
                className="kg-type-badge"
                aria-label={typeMeta(selectedNode.entity.entity_type).label}
                style={{ background: typeColor(selectedNode.entity.entity_type) }}
              >
                {typeMeta(selectedNode.entity.entity_type).badge}
              </span>
              <strong className="kg-detail-label">
                {entityDisplayName(selectedNode.entity)}
              </strong>
              <span className="kg-detail-type muted">
                {typeMeta(selectedNode.entity.entity_type).label}
              </span>
            </div>

          <div className="kg-detail-panel" aria-label="Entity connections">
            <div className="kg-conn-head-row">
              <h4 className="kg-detail-section-label">
                Connections ({neighborSummaries.length})
              </h4>
              <button
                type="button"
                className="kg-mini-link-btn"
                aria-pressed={mergeCheckedIds.has(selectedNode.entity.id)}
                onClick={() => toggleMergeChecked(selectedNode.entity.id)}
              >
                {mergeCheckedIds.has(selectedNode.entity.id) ? "✓ In merge list" : "+ Merge list"}
              </button>
            </div>

            {neighborSummaries.length === 0 ? (
              <p className="kg-status muted">No connections.</p>
            ) : (
              <ul className="kg-edge-list kg-conn-list">
                {neighborSummaries.map(item => (
                  <li key={item.id} className="kg-edge-item kg-conn-item">
                    <div className="kg-conn-row-main">
                      <button
                        type="button"
                        className="kg-conn-name-btn"
                        title={`Focus ${item.label}`}
                        onClick={() => {
                          if (isPhone) setPhoneSheet(null);
                          const ent = nbEntityRef.current.get(item.id);
                          if (ent) handleFocus(ent);
                          else loadNeighborhood(item.id);
                        }}
                      >
                        {item.label}
                      </button>
                      {item.entityType && item.entityType === selectedNode.entity.entity_type && (
                        <input
                          type="checkbox"
                          className="kg-rail-merge-check"
                          checked={mergeCheckedIds.has(item.id)}
                          aria-label={`Include ${item.label} in merge`}
                          title={`Add ${item.label} to merge selection`}
                          onChange={() => toggleMergeChecked(item.id)}
                        />
                      )}
                    </div>
                    <div className="kg-conn-preds muted">
                      {item.predicates.join(", ")}
                      {item.evidence > 1 ? ` · ×${item.evidence}` : ""}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>

            {/* Documents containing this entity */}
            <div className="kg-detail-panel">
              <h4 className="kg-detail-section-label">Documents ({entityDocsTotal})</h4>
              {docsLoading && entityDocs.length === 0 ? (
              <p className="kg-status muted">Loading documents...</p>
            ) : docsError && entityDocs.length === 0 ? (
              <p className="kg-status status-error">{docsError}</p>
            ) : entityDocs.length === 0 ? (
              <p className="kg-status muted">No documents.</p>
            ) : (
              <>
              <ul className="kg-doc-list">
                {entityDocs.map(doc => {
                  const name = doc.title || doc.original_filename;
                  return (
                    <li key={doc.id} className="kg-doc-item">
                      {onOpenDocument ? (
                        <button
                          type="button"
                          className="kg-doc-link"
                          title={doc.original_filename}
                          onClick={() => onOpenDocument(doc.id)}
                        >
                          {name}
                        </button>
                      ) : (
                        <span title={doc.original_filename}>{name}</span>
                      )}
                    </li>
                  );
                })}
              </ul>
              {docsError && <p className="kg-status status-error">{docsError}</p>}
              {entityDocs.length < entityDocsTotal && (
                <button
                  type="button"
                  className="kg-ctrl-btn"
                  onClick={() => void loadMoreEntityDocs()}
                  disabled={docsLoadingMore}
                >
                  {docsLoadingMore ? "Loading..." : "Load more"}
                </button>
              )}
              </>
              )}
            </div>

            {/* Unmerge action — reverses a prior merge on this entity (was "Split") */}
            <div className="kg-split-section">
              <h4 className="kg-detail-section-label">Identity</h4>
              {splitConfirmId === selectedNode.entity.id ? (
                <div className="kg-split-confirm">
                  <span className="kg-split-warn">Undo the merge on this entity?</span>
                  <button
                    type="button"
                    className="kg-split-btn confirm"
                    disabled={splitPending}
                    onClick={() => void handleSplitConfirm()}
                  >
                    {splitPending ? "Unmerging..." : "Yes, unmerge"}
                  </button>
                  <button
                    type="button"
                    className="kg-split-btn cancel"
                    disabled={splitPending}
                    onClick={handleSplitCancel}
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className="kg-split-btn"
                  onClick={() => handleSplitRequest(selectedNode.entity.id)}
                >
                  Unmerge
                </button>
              )}
              {splitError && (
                <p role="alert" className="kg-status status-error">
                  {splitError}
                </p>
              )}

              {/* Rename: display-name override (fix an OCR'd name); id + edges unchanged. */}
              {renameOpen ? (
                <div className="kg-rename">
                  <input
                    type="text"
                    className="kg-merge-search"
                    aria-label="New display name for this entity"
                    value={renameValue}
                    onChange={e => setRenameValue(e.target.value)}
                  />
                  <button
                    type="button"
                    className="kg-split-btn confirm"
                    disabled={renamePending}
                    onClick={() => void handleRename()}
                  >
                    {renamePending ? "Saving..." : "Save"}
                  </button>
                  <button
                    type="button"
                    className="kg-split-btn cancel"
                    disabled={renamePending}
                    onClick={() => setRenameOpen(false)}
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <button type="button" className="kg-split-btn" onClick={openRename}>
                  Rename...
                </button>
              )}

          {mode === "advanced" && (
            <>
              {splitOpen ? (
                <div className="kg-split-form">
                  <span className="kg-split-warn">
                    Split &quot;{selectedNode.entity.normalized_value}&quot; into two:
                  </span>
                  <input
                    type="text"
                    className="kg-merge-search"
                    aria-label={`Part A (stays ${typeMeta(selectedNode.entity.entity_type).label})`}
                    placeholder="Part A"
                    value={splitA}
                    onChange={e => setSplitA(e.target.value)}
                  />
                  <div className="kg-split-b">
                    <input
                      type="text"
                      className="kg-merge-search"
                      aria-label="Part B value"
                      placeholder="Part B"
                      value={splitB}
                      onChange={e => setSplitB(e.target.value)}
                    />
                    <select
                      aria-label="Part B type"
                      value={splitBType}
                      onChange={e => setSplitBType(e.target.value)}
                    >
                      {KG_TYPE_ORDER.map(t => (
                        <option key={t} value={t}>
                          {typeMeta(t).label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <input
                    type="text"
                    className="kg-merge-search"
                    aria-label="Edge predicate linking the two parts"
                    placeholder="Edge (e.g. HAS_POSTAL_CODE)"
                    value={splitPredicate}
                    onChange={e => setSplitPredicate(e.target.value)}
                  />
                  <div className="kg-split-actions">
                    <button
                      type="button"
                      className="kg-split-btn confirm"
                      disabled={splitDecomposePending || !splitA.trim() || !splitB.trim()}
                      onClick={() => void handleDecompose()}
                    >
                      {splitDecomposePending ? "Splitting..." : "Split"}
                    </button>
                    <button
                      type="button"
                      className="kg-split-btn cancel"
                      disabled={splitDecomposePending}
                      onClick={() => setSplitOpen(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <button type="button" className="kg-split-btn" onClick={openSplit}>
                  Split into two...
                </button>
              )}
            </>
          )}
            </div>
          </div>
        )}
      </>
    );
  }

  // ---- Render ----

  const cappedMessage =
    graphTotal > MAX_NODES
      ? `Showing ${MAX_NODES} of ${graphTotal} nodes — oldest/lowest-degree pruned.`
      : null;

  return (
    <>
    <div className="kg-panel">
      {/* Stats header */}
      {!standalone && (
      <div className="kg-stats-header" aria-label="Knowledge graph statistics">
        {statsError ? (
          <span role="alert" className="status-error">
            {statsError}
          </span>
        ) : stats && typeof stats.entity_count === "number" ? (
          <>
            <span className="kg-stat">
              <strong className="kg-stat-value">{stats.entity_count.toLocaleString()}</strong>
              {" entities"}
            </span>
            <span className="kg-stat">
              <strong className="kg-stat-value">{stats.edge_count.toLocaleString()}</strong>
              {" relations"}
            </span>
            {mode === "advanced" && (
            stats.by_type.map(t => (
              <span key={t.entity_type} className="kg-stat">
                <span
                  className="kg-type-dot"
                  aria-hidden="true"
                  style={{ background: typeColor(t.entity_type) }}
                />
                <strong className="kg-stat-value">{t.count.toLocaleString()}</strong>
                {" " + typeMeta(t.entity_type).label}
              </span>
            ))
            )}
          </>
        ) : (
          <span role="status" className="muted">
            Loading stats...
          </span>
        )}
      </div>
      )}

      {isPhone && (
        <div className="kg-phone-bar" role="group" aria-label="Graph panels">
          <button
            type="button"
            className="kg-ctrl-btn"
            onClick={() => setPhoneSheet("entities")}
            aria-expanded={phoneSheet === "entities"}
          >
            Entities
          </button>
          <button
            type="button"
            className="kg-ctrl-btn"
            disabled={!selectedNode}
            onClick={() => setPhoneSheet("details")}
            aria-expanded={phoneSheet === "details"}
          >
            Details{selectedNode ? ` (${neighborSummaries.length})` : ""}
          </button>
          {mergeCheckedIds.size > 0 && (
            <button
              type="button"
              className="kg-ctrl-btn kg-phone-merge-count"
              onClick={() => setPhoneSheet("entities")}
            >
              {mergeCheckedIds.size} selected
            </button>
          )}
        </div>
      )}

      {/* Three-column layout on laptop; graph-first + bottom sheets on phone */}
      <div
        ref={kgLayoutRef}
        className={`kg-layout${standalone ? " kg-layout-standalone" : ""}${isPhone ? " kg-layout-phone" : ""}`}
        style={standalone || isFullscreen || isPhone ? undefined : layoutHeight ? { height: `${layoutHeight}px` } : undefined}
      >
        {!isPhone && (
          <aside className="kg-entity-rail" aria-label="Entity browser" style={{ flexBasis: `${railWidth}px` }}>
            {renderEntityRailBody()}
          </aside>
        )}

        {!isPhone && (
          <div
            className="kg-rail-resizer"
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize entity column width"
            aria-valuenow={railWidth}
            aria-valuemin={KG_RAIL_MIN_W}
            aria-valuemax={KG_RAIL_MAX_W}
            title="Drag to resize the entity list (double-click to reset)"
            tabIndex={0}
            onPointerDown={startRailResize}
            onDoubleClick={() => persistRailWidth(KG_RAIL_DEFAULT_W)}
            onKeyDown={handleRailResizerKeyDown}
          />
        )}

        {/* Center: canvas / flow area (fullscreen target — toolbar lives inside it) */}
        <div className="kg-canvas-area" ref={canvasAreaRef}>
          <div className="kg-controls">
            {(mode === "advanced" || graphMode === "flow") && (
            <div className="kg-mode-toggle" role="group" aria-label="Graph presentation mode">
              <button
                type="button"
                className={`kg-mode-btn${graphMode === "canvas" ? " active" : ""}`}
                aria-pressed={graphMode === "canvas"}
                onClick={() => setGraphMode("canvas")}
              >
                Canvas view
              </button>
              <button
                type="button"
                className={`kg-mode-btn${graphMode === "flow" ? " active" : ""}`}
                aria-pressed={graphMode === "flow"}
                onClick={() => setGraphMode("flow")}
              >
                Flow view
              </button>
            </div>
            )}
            {graphMode === "canvas" && graphNodes.length > 0 && (
              <>
                <button
                  type="button"
                  className="kg-ctrl-btn"
                  onClick={() => graphRef.current?.zoomToFit(400, 40)}
                >
                  Fit view
                </button>
                <button type="button" className="kg-ctrl-btn" onClick={handleReset}>
                  Reset graph
                </button>
                {mode === "advanced" && (
                <label className="kg-spread">
                  <span>Spread</span>
                  <input
                    type="range"
                    min={SPREAD_MIN}
                    max={SPREAD_MAX}
                    step={1}
                    value={spread}
                    aria-label={`Spread nodes (${spread} of ${SPREAD_MAX})`}
                    onChange={e => setSpread(Number(e.target.value))}
                  />
                </label>
                )}
              </>
            )}
            <span className="kg-controls-spacer" />
            <button
              type="button"
              className="kg-ctrl-btn kg-fs-btn"
              aria-label={isFullscreen ? "Exit full screen" : "Full screen"}
              onClick={toggleFullscreen}
            >
              <svg
                width="12"
                height="12"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                aria-hidden="true"
              >
                <path d="M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4" />
              </svg>
              {isFullscreen ? "Exit full screen" : "Full screen"}
            </button>
            {!standalone && (
              <button
                type="button"
                className="kg-ctrl-btn kg-popout-btn"
                aria-label="Open graph in new window"
                title="Open this graph in its own browser window"
                onClick={openKgWindow}
              >
                ↗ New window
              </button>
            )}
          </div>

          {graphMode === "canvas" && focusRoots.length > 0 && (
            <ul className="kg-chips" aria-label="Entities in the graph">
              {focusRoots.map(root => (
                <li key={root.id} className="kg-chip">
                  <button
                    type="button"
                    className="kg-chip-focus"
                    aria-label={`Focus ${root.label}`}
                    title="Focus / highlight"
                    onClick={() => focusChip(root.id)}
                  >
                    {"○"}
                  </button>
                  <span className="kg-chip-label" title={root.label}>
                    {root.label}
                  </span>
                  <button
                    type="button"
                    className="kg-chip-remove"
                    aria-label={`Remove ${root.label} from the graph`}
                    title="Remove"
                    onClick={() => removeChip(root.id)}
                  >
                    {"×"}
                  </button>
                </li>
              ))}
            </ul>
          )}

          {graphMode === "canvas" && cappedMessage && (
            <p className="kg-cap-warning" aria-live="polite">
              {cappedMessage}
            </p>
          )}

          {graphMode === "flow" ? (
            <KgFlowView
              seedId={flowSeedId ?? focusId}
              onSelectEntity={handleFlowSelectEntity}
            />
          ) : graphNodes.length === 0 ? (
            <div className="kg-empty" role="status">
              <p>Select an entity from the list to explore its connections.</p>
            </div>
          ) : (
            <div className="kg-canvas-wrap" ref={canvasWrapRef}>
              <ForceGraph2D
                ref={graphRef}
                graphData={{
                  nodes: graphNodes as unknown as NodeObject[],
                  links: graphEdges as unknown as LinkObject[],
                }}
                nodeId="id"
                nodeVal="val"
                nodeLabel="label"
                nodeColor="color"
                width={canvasWidth}
                height={canvasHeight}
                cooldownTicks={reduced ? 0 : undefined}
                warmupTicks={reduced ? 0 : undefined}
                // Keep redrawing while the selection ripple plays; otherwise the canvas may sleep.
                autoPauseRedraw={!selectAnimating}
                enableNodeDrag={!reduced}
                onNodeDragEnd={(node) => {
                  // Pin where the user dropped it so a fanned-out hub stays spread.
                  node.fx = node.x;
                  node.fy = node.y;
                }}
                linkColor={linkColor}
                linkWidth={linkWidth}
                linkLabel={(link: unknown) => (link as unknown as GraphLink).predicate}
                linkDirectionalArrowLength={3.5}
                linkDirectionalArrowRelPos={1}
                onEngineStop={() => graphRef.current?.zoomToFit(reduced ? 0 : 400, 40)}
                nodeVisibility={nodeVisible}
                linkVisibility={linkVisible}
                onNodeHover={handleNodeHover}
                onNodeClick={handleNodeClick}
                onBackgroundClick={handleBackgroundClick}
                onZoom={handleZoom}
                onRenderFramePre={planLabelsForFrame}
                nodeCanvasObjectMode={() => "replace"}
                nodeCanvasObject={nodeCanvasObject}
                linkCanvasObjectMode={() => "after"}
                linkCanvasObject={linkCanvasObject}
              />
            </div>
          )}

          {focusLoading && (
            <p role="status" className="kg-status muted">
              Loading neighborhood...
            </p>
          )}
          {focusError && (
            <p role="alert" className="kg-status status-error">
              {focusError}
            </p>
          )}
        </div>

        {!isPhone && (
          <aside className="kg-detail-rail" aria-label="Entity details">
            {renderDetailBody()}
          </aside>
        )}
      </div>

      {isPhone && phoneSheet && (
        <div
          className="kg-sheet-backdrop"
          onClick={(e) => { if (e.target === e.currentTarget) setPhoneSheet(null); }}
        >
          <div
            className="kg-phone-sheet"
            role="dialog"
            aria-modal="true"
            aria-label={phoneSheet === "entities" ? "Entities and merge" : "Entity connections and details"}
          >
            <div className="kg-sheet-head">
              <strong>{phoneSheet === "entities" ? "Entities & merge" : "Entity details"}</strong>
              <button
                type="button"
                className="kg-sheet-close"
                aria-label="Close panel"
                onClick={() => setPhoneSheet(null)}
              >
                ✕
              </button>
            </div>
            <div className={`kg-sheet-body${phoneSheet === "entities" ? " kg-sheet-body-entities" : ""}`}>
              {phoneSheet === "entities" ? (
                <div className="kg-entity-rail kg-entity-rail-sheet">{renderEntityRailBody()}</div>
              ) : (
                <div className="kg-detail-sheet-inner">{renderDetailBody()}</div>
              )}
            </div>
          </div>
        </div>
      )}

      {mergeMsg && (
        <p
          role={mergeMsg.isError ? "alert" : "status"}
          className={`kg-status${mergeMsg.isError ? " status-error" : " kg-merge-success"}`}
        >
          {mergeMsg.text}
        </p>
      )}

      {graphNodes.length > 0 && (() => {
        const present = Array.from(new Set(graphEdges.map(e => e.predicate))).sort();
        const allPreds = Array.from(new Set([...present, ...ALL_KNOWN_KG_PREDICATES])).sort();
        const isDefault = enabledPredicates.size === DEFAULT_MEANINGFUL_PREDICATES.length &&
          DEFAULT_MEANINGFUL_PREDICATES.every(p => enabledPredicates.has(p));
        return (
          <div className="kg-pred-filter">
            <button
              type="button"
              className="kg-pred-filter-btn"
              aria-expanded={predFilterOpen}
              aria-label="Filter relationship types"
              onClick={() => setPredFilterOpen(v => !v)}
            >
              Relations ({enabledPredicates.size}/{allPreds.length})
            </button>
            {!isDefault && (
              <button
                type="button"
                className="link-button kg-pred-reset"
                aria-label="Reset predicates to default"
                onClick={() => setEnabledPredicates(new Set(DEFAULT_MEANINGFUL_PREDICATES))}
              >
                Default
              </button>
            )}
            {predFilterOpen && (
              <div className="kg-pred-pop" role="group" aria-label="Relationship types">
                {allPreds.map(pred => {
                  const on = enabledPredicates.has(pred);
                  return (
                    <label key={pred} className="kg-pred-opt">
                      <input
                        type="checkbox"
                        checked={on}
                        onChange={() => {
                          setEnabledPredicates(prev => {
                            const next = new Set(prev);
                            if (next.has(pred)) next.delete(pred);
                            else next.add(pred);
                            return next;
                          });
                        }}
                      />
                      <span>{pred}</span>
                    </label>
                  );
                })}
              </div>
            )}
          </div>
        );
      })()}

      {/* Type legend (only when there are graph nodes) */}
      {graphNodes.length > 0 && (
        <ul className="kg-legend" aria-label="Entity type legend — toggle to filter">
          {KG_TYPE_ORDER.map(type => {
            const m = typeMeta(type);
            if (!graphNodes.some(n => n.entityType === type)) return null;
            const on = !hiddenTypes.has(type);
            return (
              <li key={type} className="kg-legend-item">
                <button
                  type="button"
                  className={`kg-legend-toggle${on ? "" : " off"}`}
                  aria-pressed={on}
                  aria-label={`${on ? "Hide" : "Show"} ${m.label} nodes`}
                  onClick={() => toggleTypeFilter(type)}
                >
                  <span className="kg-type-dot" aria-hidden="true" style={{ background: m.color }} />
                  {m.label}
                </button>
              </li>
            );
          })}
          <li className="kg-legend-item kg-legend-state">
            <span className="kg-state-swatch added" aria-hidden="true" />
            Added
          </li>
          <li className="kg-legend-item kg-legend-state">
            <span className="kg-state-swatch selected" aria-hidden="true" />
            Selected
          </li>
          {hiddenTypes.size > 0 && (
            <li className="kg-legend-item">
              <button
                type="button"
                className="kg-legend-reset"
                onClick={() => setHiddenTypes(new Set())}
              >
                Show all ({hiddenTypes.size} hidden)
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
      {mergeModalItems && (
        <UniteEntitiesModal
          items={mergeModalItems}
          initialSurvivorId={mergeModalItems[0]?.id}
          onClose={() => setMergeModalItems(null)}
          onCompleted={handleRailUniteCompleted}
        />
      )}
      <ActionToast
        open={railUndo !== null}
        message={railUndo?.message ?? ""}
        actionLabel="Undo"
        busyLabel="Undoing…"
        onAction={railUndo ? handleRailUndo : null}
        actionBusy={railUndoBusy}
        onClose={() => setRailUndo(null)}
        durationMs={5000}
        pauseOnHover
        showDrain
        showClose
        ariaLabel="Graph merge result"
        closeLabel="Dismiss merge result"
      />
    </>
  );
}

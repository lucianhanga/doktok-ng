import { useEffect, useId, useMemo, useState, type JSX, type KeyboardEvent } from "react";

import {
  entityDisplayName,
  fetchKgNeighborhood,
  fetchKgPathBetween,
  type KgEdge,
  type KgEntity,
  type KgNeighborhood,
  type KgPathBetween,
} from "./api";
import { entityTypeMeta } from "./entityTypes";

const COL_SEED = 120;
const COL_PRED = 345;
const COL_TARGET = 635;
const COL_HOP2 = 905;
const CARD_W = 205;
const CARD_H = 40;
const PRED_W = 124;
const PRED_H = 26;
const START_Y = 84;
const ROW_PITCH = 52;
const MAX_FLOW_TARGETS = 80;
const MAX_FLOW_HOP2 = 14;
const TRACE_MAX_HOPS = 4;

const COL_HEAD_Y = 32;

interface FlowCardData {
  id: string;
  label: string;
  entityType: string;
}

function cardData(e: KgEntity): FlowCardData {
  return { id: e.id, label: entityDisplayName(e), entityType: e.entity_type };
}

function pairKey(a: string, b: string): string {
  return a < b ? `${a}|${b}` : `${b}|${a}`;
}

export interface KgFlowViewProps {
  seedId: string | null;
  onSelectEntity: (entityId: string) => void;
}

export function KgFlowView({ seedId, onSelectEntity }: KgFlowViewProps): JSX.Element {
  const [nb, setNb] = useState<KgNeighborhood | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [includeSecondHop, setIncludeSecondHop] = useState(true);
  const [zoom, setZoom] = useState(1);

  const [pathFrom, setPathFrom] = useState("");
  const [pathTo, setPathTo] = useState("");
  const [trace, setTrace] = useState<KgPathBetween | null>(null);
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceError, setTraceError] = useState<string | null>(null);

  const markerId = `kg-flow-arr-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;

  useEffect(() => {
    if (!seedId) {
      setNb(null);
      return;
    }
    const c = new AbortController();
    setLoading(true);
    setError(null);
    fetchKgNeighborhood(
      seedId,
      { hops: includeSecondHop ? 2 : 1, edge_limit: 300 },
      c.signal,
    )
      .then(data => {
        if (c.signal.aborted) return;
        setNb(data);
        setLoading(false);
        setTrace(null);
      })
      .catch(err => {
        if (c.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Could not load flow.");
        setLoading(false);
      });
    return () => c.abort();
  }, [seedId, includeSecondHop]);

  const layout = useMemo(() => {
    if (!nb || !nb.focus) return null;
    const seedEntity = nb.focus;
    const seedKey = seedEntity.id;
    const byId = new Map<string, FlowCardData>();
    byId.set(seedKey, cardData(seedEntity));
    for (const n of nb.nodes) {
      if (n.id !== seedKey) byId.set(n.id, cardData(n));
    }

    // starEdges connect seed to direct neighbors; otherEndpoint is the direct neighbor id.
    const predsByTarget = new Map<string, Set<string>>();
    const predEdges = new Map<string, KgEdge[]>();
    for (const e of nb.edges) {
      let otherId: string | null = null;
      if (e.src_entity_id === seedKey && e.dst_entity_id !== seedKey) otherId = e.dst_entity_id;
      else if (e.dst_entity_id === seedKey && e.src_entity_id !== seedKey) otherId = e.src_entity_id;
      if (!otherId) continue;
      if (!predsByTarget.has(otherId)) predsByTarget.set(otherId, new Set());
      predsByTarget.get(otherId)!.add(e.predicate);
      const pk = `${otherId}::${e.predicate}`;
      const list = predEdges.get(pk) ?? [];
      list.push(e);
      predEdges.set(pk, list);
    }

    const labelOf = (id: string) => byId.get(id)?.label ?? id;
    const lanePreds = Array.from(
      new Set([...predsByTarget.values()].flatMap(s => [...s])),
    ).sort((a, b) => a.localeCompare(b));

    const orderedTargets: string[] = [];
    const targetPreds = new Map<string, Set<string>>();
    for (const p of lanePreds) {
      const tids = [...predsByTarget.entries()]
        .filter(([, ps]) => ps.has(p))
        .map(([tid]) => tid)
        .sort((a, b) => labelOf(a).localeCompare(b));
      for (const tid of tids) {
        if (!targetPreds.has(tid)) {
          targetPreds.set(tid, new Set());
          orderedTargets.push(tid);
        }
        targetPreds.get(tid)!.add(p);
      }
    }

    const totalDirect = orderedTargets.length;
    const shownTargets = orderedTargets.slice(0, MAX_FLOW_TARGETS);
    const targetPos = new Map<string, { x: number; y: number }>();
    shownTargets.forEach((tid, i) => {
      targetPos.set(tid, { x: COL_TARGET, y: START_Y + i * ROW_PITCH });
    });

    const rawPredPos = new Map<string, number>();
    lanePreds.forEach(p => {
      const ys: number[] = [];
      for (const tid of shownTargets) {
        if (targetPreds.get(tid)?.has(p)) ys.push(targetPos.get(tid)!.y);
      }
      if (ys.length) rawPredPos.set(p, ys.reduce((s, y) => s + y, 0) / ys.length);
    });
    // Nudge overlapping predicate pills apart so they never collide vertically.
    const sortedPreds = [...rawPredPos.entries()].sort((a, b) => a[1] - b[1]);
    const predPos = new Map<string, number>();
    let prevY = -Infinity;
    for (const [p, y] of sortedPreds) {
      const yy = Math.max(y, prevY + (PRED_H + 6));
      predPos.set(p, yy);
      prevY = yy;
    }

    const meanY =
      shownTargets.length > 0
        ? shownTargets.reduce((s, tid) => s + targetPos.get(tid)!.y, 0) / shownTargets.length
        : 200;
    const seedY = Math.max(70, Math.min(meanY, START_Y + shownTargets.length * ROW_PITCH));
    const flowHeight = Math.max(
      360,
      START_Y + Math.max(shownTargets.length, 6) * ROW_PITCH + 60,
      prevY + 60,
    );

    // Second-hop cards: nodes reached via a displayed target (present in hops=2 fetch).
    const directAll = new Set<string>([seedKey, ...orderedTargets]);
    const shIds: string[] = [];
    const shLinks: { from: string; to: string }[] = [];
    const seenSh = new Set<string>();
    for (const fromId of shownTargets) {
      for (const e of nb.edges) {
        let otherId: string | null = null;
        if (e.src_entity_id === fromId) otherId = e.dst_entity_id;
        else if (e.dst_entity_id === fromId) otherId = e.src_entity_id;
        if (!otherId || directAll.has(otherId)) continue;
        if (!byId.has(otherId)) continue;
        shLinks.push({ from: fromId, to: otherId });
        if (!seenSh.has(otherId) && shIds.length < MAX_FLOW_HOP2) {
          seenSh.add(otherId);
          shIds.push(otherId);
        }
      }
    }
    const hop2Pos = new Map<string, { x: number; y: number }>();
    const shPitch = Math.max(ROW_PITCH, Math.min(80, (flowHeight - START_Y - 20) / Math.max(1, shIds.length)));
    shIds.forEach((id, i) => {
      hop2Pos.set(id, { x: COL_HOP2, y: START_Y + i * shPitch });
    });

    const allOptions = [...byId.values()].sort((a, b) => a.label.localeCompare(b.label));

    return {
      seedEntity,
      byId,
      lanePreds,
      predPos,
      targetPos,
      shownTargets,
      targetPreds,
      totalDirect,
      hop2Pos,
      shLinks,
      seedY,
      flowHeight,
      allOptions,
      predEdges,
    };
  }, [nb]);

  // Reset From / To defaults when the seed or neighborhood reloads.
  useEffect(() => {
    if (!layout) return;
    setPathFrom(layout.seedEntity.id);
    setPathTo(layout.shownTargets.find(t => t !== layout.seedEntity.id) ?? "");
  }, [layout]);

  const pathNodeSet = useMemo(
    () => new Set(trace?.found ? trace.path_node_ids : []),
    [trace],
  );
  const pathEdgeIds = useMemo(
    () => new Set(trace?.found ? trace.edges.map(e => e.id) : []),
    [trace],
  );
  const pathPairs = useMemo(() => {
    const s = new Set<string>();
    if (trace?.found) {
      const ids = trace.path_node_ids;
      for (let i = 0; i < ids.length - 1; i++) s.add(pairKey(ids[i], ids[i + 1]));
    }
    return s;
  }, [trace]);

  const traceSteps = useMemo(() => {
    if (!trace?.found) return { firstLabel: "", hops: [] };
    const labels = new Map<string, string>();
    if (layout) {
      for (const [id, c] of layout.byId) labels.set(id, c.label);
    }
    for (const n of trace.nodes) labels.set(n.id, entityDisplayName(n));
    const nameOf = (id: string) => labels.get(id) ?? `${id.slice(0, 8)}…`;
    const ids = trace.path_node_ids;
    const steps: { toId: string; toLabel: string; pred: string; forward: boolean }[] = [];
    for (let i = 0; i < ids.length - 1; i++) {
      const u = ids[i];
      const v = ids[i + 1];
      const e = trace.edges.find(
        ed =>
          (ed.src_entity_id === u && ed.dst_entity_id === v) ||
          (ed.src_entity_id === v && ed.dst_entity_id === u),
      );
      steps.push({
        toId: v,
        toLabel: nameOf(v),
        pred: e?.predicate ?? "RELATED_TO",
        forward: e ? e.src_entity_id === u : true,
      });
    }
    return { firstLabel: nameOf(ids[0]), hops: steps };
  }, [trace, layout]);

  async function runTrace(): Promise<void> {
    if (!pathFrom || !pathTo || pathFrom === pathTo) return;
    setTraceLoading(true);
    setTraceError(null);
    try {
      const res = await fetchKgPathBetween(pathFrom, pathTo, TRACE_MAX_HOPS);
      setTrace(res);
    } catch (err) {
      setTraceError(err instanceof Error ? err.message : "Could not trace path.");
    } finally {
      setTraceLoading(false);
    }
  }

  function renderCard(
    id: string,
    x: number,
    y: number,
    isSeed: boolean,
  ): JSX.Element | null {
    const c = layout?.byId.get(id);
    if (!c) return null;
    const onPath = pathNodeSet.has(id);
    const dim = Boolean(trace?.found) && !onPath;
    const highlighted = isSeed || (trace?.found ? onPath : false);
    const left = x - CARD_W / 2;
    const top = y - CARD_H / 2;
    const maxChars = 30;
    const shortLabel = c.label.length > maxChars ? `${c.label.slice(0, maxChars - 1)}…` : c.label;
    return (
      <g
        key={`${id}@${x}`}
        data-testid={`flow-card-${id}`}
        className="kg-flow-card"
        role="button"
        tabIndex={0}
        aria-label={`Select ${c.label} (${entityTypeMeta(c.entityType).label})`}
        opacity={dim ? 0.22 : 1}
        style={{ cursor: "pointer" }}
        onClick={() => onSelectEntity(id)}
        onKeyDown={(ev: KeyboardEvent<SVGGElement>) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            onSelectEntity(id);
          }
        }}
      >
        <title>{`${c.label} — ${entityTypeMeta(c.entityType).label} (click to make seed)`}</title>
        <rect
          x={left}
          y={top}
          width={CARD_W}
          height={CARD_H}
          rx={8}
          fill="var(--surface)"
          stroke={highlighted ? "var(--accent)" : "var(--border-strong)"}
          strokeWidth={highlighted ? 2 : 1.2}
        />
        <rect x={left} y={top} width={7} height={CARD_H} rx={3} fill={entityTypeMeta(c.entityType).color} />
        <text x={left + 15} y={y - 2} className="kg-flow-card-title" fontSize={11.5} fontWeight={600}>
          {shortLabel}
        </text>
        <text x={left + 15} y={y + 12} className="kg-flow-card-sub" fontSize={9.5}>
          {entityTypeMeta(c.entityType).label}
        </text>
      </g>
    );
  }

  function curve(
    key: string,
    x1: number,
    y1: number,
    x2: number,
    y2: number,
    onPath: boolean,
    arrow: boolean,
  ): JSX.Element {
    const bend = Math.max(30, Math.abs(x2 - x1) * 0.45);
    const d = `M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`;
    return (
      <path
        key={key}
        d={d}
        fill="none"
        stroke={onPath ? "var(--accent)" : "var(--accent-strong)"}
        strokeWidth={onPath ? 2.6 : 1.4}
        strokeOpacity={trace?.found ? (onPath ? 0.95 : 0.09) : 0.38}
        markerEnd={arrow ? `url(#${markerId})` : undefined}
      />
    );
  }

  if (!seedId) {
    return (
      <div className="kg-flow-empty" role="status">
        <p>Select an entity from the list to explore its flow.</p>
      </div>
    );
  }

  const tracing = Boolean(trace?.found);

  return (
    <div className="kg-flow" data-testid="kg-flow-view">
      <div className="kg-flow-bar">
        <label className="kg-flow-trace-field">
          <span className="kg-flow-sr">From</span>
          <select
            aria-label="Path start"
            value={pathFrom}
            onChange={e => setPathFrom(e.target.value)}
          >
            {(layout?.allOptions ?? []).map(o => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        <span className="kg-flow-arrow" aria-hidden="true">
          →
        </span>
        <label className="kg-flow-trace-field">
          <span className="kg-flow-sr">To</span>
          <select
            aria-label="Path end"
            value={pathTo}
            onChange={e => setPathTo(e.target.value)}
          >
            {(layout?.allOptions ?? []).map(o => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className={`kg-ctrl-btn${tracing ? " kg-ctrl-btn-active" : ""}`}
          disabled={!pathFrom || !pathTo || pathFrom === pathTo || traceLoading}
          onClick={() => void runTrace()}
        >
          {traceLoading ? "Tracing..." : "Trace path"}
        </button>
        {trace && (
          <button type="button" className="kg-ctrl-btn" onClick={() => setTrace(null)}>
            Clear trace
          </button>
        )}
        <label className="kg-flow-hop2-toggle" title="Include second-hop connections (up to 2 hops)">
          <input
            type="checkbox"
            checked={includeSecondHop}
            onChange={e => setIncludeSecondHop(e.target.checked)}
          />
          <span>2nd hop</span>
        </label>
        <span className="kg-flow-zoom">
          <button
            type="button"
            className="kg-ctrl-btn"
            aria-label="Zoom flow out"
            onClick={() => setZoom(z => Math.max(0.5, Number((z - 0.2).toFixed(2))))}
          >
            −
          </button>
          <button
            type="button"
            className="kg-ctrl-btn"
            title="Reset flow zoom to 100%"
            onClick={() => setZoom(1)}
          >
            {Math.round(zoom * 100)}%
          </button>
          <button
            type="button"
            className="kg-ctrl-btn"
            aria-label="Zoom flow in"
            onClick={() => setZoom(z => Math.min(2.4, Number((z + 0.2).toFixed(2))))}
          >
            +
          </button>
        </span>
      </div>

      {trace && trace.found && (
        <div className="kg-flow-path-strip" role="region" aria-label="Traced path">
          <span className="kg-flow-path-meta">
            Path ({traceSteps.hops.length} {traceSteps.hops.length === 1 ? "hop" : "hops"}):
          </span>
          <strong className="kg-flow-path-node">{traceSteps.firstLabel}</strong>
          {traceSteps.hops.map((s, idx) => (
            <span key={`${s.toId}-${idx}`} className="kg-flow-path-step">
              <span className="kg-flow-path-pred">
                {s.forward ? `— ${s.pred} →` : `← ${s.pred} —`}
              </span>
              <strong className="kg-flow-path-node">{s.toLabel}</strong>
            </span>
          ))}
        </div>
      )}
      {trace && !trace.found && (
        <p className="kg-flow-trace-note" role="status">
          No path found between these entities within {TRACE_MAX_HOPS} hops.
        </p>
      )}
      {traceError && (
        <p role="alert" className="kg-status status-error">
          {traceError}
        </p>
      )}

      {loading && !layout ? (
        <p role="status" className="kg-status muted">
          Loading flow...
        </p>
      ) : error ? (
        <p role="alert" className="kg-status status-error">
          {error}
        </p>
      ) : layout ? (
        <div className="kg-flow-wrap">
          <svg
            data-testid="kg-flow-svg"
            width={`${Math.round(zoom * 100)}%`}
            viewBox={`0 0 1040 ${layout.flowHeight}`}
            preserveAspectRatio="xMidYMin meet"
            style={{
              aspectRatio: `1040 / ${layout.flowHeight}`,
              display: "block",
              maxWidth: "none",
            }}
            role="img"
            aria-label="Layered flow graph"
          >
            <defs>
              <marker
                id={markerId}
                viewBox="0 0 10 10"
                refX={8}
                refY={5}
                markerWidth={6}
                markerHeight={6}
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--muted, #8b98a8)" />
              </marker>
            </defs>

            <text x={COL_SEED} y={COL_HEAD_Y} textAnchor="middle" className="kg-flow-col-head">
              SEED ENTITY
            </text>
            <text x={COL_PRED} y={COL_HEAD_Y} textAnchor="middle" className="kg-flow-col-head">
              RELATION
            </text>
            <text x={COL_TARGET} y={COL_HEAD_Y} textAnchor="middle" className="kg-flow-col-head">
              CONNECTED ENTITY
            </text>
            <text x={COL_HOP2} y={COL_HEAD_Y} textAnchor="middle" className="kg-flow-col-head">
              SECOND HOP
            </text>

            {/* Seed -> predicate curves */}
            {layout.lanePreds.map(p => {
              const py = layout.predPos.get(p);
              if (py === undefined) return null;
              const laneHot =
                tracing &&
                layout.shownTargets.some(
                  tid =>
                    layout.targetPreds.has(tid) &&
                    pathNodeSet.has(tid) &&
                    pathPairs.has(pairKey(layout.seedEntity.id, tid)) &&
                    layout.targetPreds.get(tid)!.has(p),
                );
              return curve(
                `s-${p}`,
                COL_SEED + CARD_W / 2,
                layout.seedY,
                COL_PRED - PRED_W / 2,
                py,
                laneHot,
                false,
              );
            })}

            {/* Predicate -> target curves */}
            {layout.shownTargets.map(tid => {
              const tp = layout.targetPos.get(tid)!;
              const ps = layout.targetPreds.get(tid)!;
              return [...ps].map(p => {
                const py = layout.predPos.get(p);
                if (py === undefined) return null;
                const edges = layout.predEdges.get(`${tid}::${p}`) ?? [];
                const onP =
                  tracing &&
                  (edges.some(e => pathEdgeIds.has(e.id)) ||
                    (pathNodeSet.has(tid) &&
                      pathPairs.has(pairKey(layout.seedEntity.id, tid))));
                return curve(
                  `p-${p}-${tid}`,
                  COL_PRED + PRED_W / 2,
                  py,
                  COL_TARGET - CARD_W / 2,
                  tp.y,
                  onP,
                  true,
                );
              });
            })}

            {/* Target -> second-hop curves */}
            {layout.shLinks.map((l, i) => {
              const fromP = layout.targetPos.get(l.from);
              const toP = layout.hop2Pos.get(l.to);
              if (!fromP || !toP) return null;
              const onP = tracing && pathPairs.has(pairKey(l.from, l.to)) && pathNodeSet.has(l.to);
              return curve(
                `sh-${l.from}-${l.to}-${i}`,
                fromP.x + CARD_W / 2,
                fromP.y,
                toP.x - CARD_W / 2,
                toP.y,
                onP,
                false,
              );
            })}

            {/* Predicate pills */}
            {layout.lanePreds.map(p => {
              const py = layout.predPos.get(p);
              if (py === undefined) return null;
              const shortP = p.length > 18 ? `${p.slice(0, 17)}…` : p;
              return (
                <g key={p}>
                  <title>{p}</title>
                  <rect
                    x={COL_PRED - PRED_W / 2}
                    y={py - PRED_H / 2}
                    width={PRED_W}
                    height={PRED_H}
                    rx={PRED_H / 2}
                    fill="var(--selected-fill)"
                    stroke="var(--accent)"
                    strokeOpacity={0.6}
                  />
                  <text
                    x={COL_PRED}
                    y={py + 3.5}
                    textAnchor="middle"
                    className="kg-flow-pred-text"
                  >
                    {shortP}
                  </text>
                </g>
              );
            })}

            {renderCard(layout.seedEntity.id, COL_SEED, layout.seedY, true)}
            {layout.shownTargets.map(tid => {
              const p = layout.targetPos.get(tid)!;
              return renderCard(tid, p.x, p.y, false);
            })}
            {[...layout.hop2Pos.keys()].map(hid => {
              const p = layout.hop2Pos.get(hid)!;
              return renderCard(hid, p.x, p.y, false);
            })}
          </svg>
          {layout.totalDirect > MAX_FLOW_TARGETS && (
            <p className="kg-status muted" style={{ padding: "0 0.5rem" }}>
              Showing {MAX_FLOW_TARGETS} of {layout.totalDirect} connected entities in Flow — switch
              to Canvas view or select a card to narrow down.
            </p>
          )}
        </div>
      ) : null}
      <p className="kg-flow-hint">Click a card to make it the seed and inspect it.</p>
    </div>
  );
}

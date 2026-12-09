'use client'

import * as React from 'react'
import { Info, Loader2, RefreshCw } from 'lucide-react'
import { apiFetch } from '@/lib/api'
import { toast } from 'sonner'
import cytoscape from 'cytoscape'

// cytoscape-fcose ships no TypeScript declarations; require with Ext cast
// eslint-disable-next-line @typescript-eslint/no-require-imports
const fcose = require('cytoscape-fcose') as cytoscape.Ext
// Guard: prevent double-registration (HMR, duplicate imports in the same module system instance)
let fcoseRegistered = false
if (!fcoseRegistered) {
  cytoscape.use(fcose)
  fcoseRegistered = true
}

interface GraphNode {
  id: string
  title: string
  description?: string | null
  path: string
  file_type: string
  source_kind: 'wiki' | 'source' | 'asset'
  tags?: string[]
  x?: number
  y?: number
}

interface GraphEdge {
  source: string
  target: string
  type: 'cites' | 'links_to'
  page?: number
}

interface GraphData {
  nodes: GraphNode[]
  edges: GraphEdge[]
}

interface Props {
  kbId: string
  focusNodeId?: string | null
  onNavigateToDoc?: (docId: string, sourceKind: string) => void
}

const COLORS_LIGHT = {
  node: '#6366f1',
  concept: '#0ea5e9',
  entity: '#f59e0b',
  source: '#94a3b8',
  hover: '#1e1b4b',
  label: '#334155',
  edge: 'rgba(99,102,241,0.15)',
  edgeHover: 'rgba(99,102,241,0.5)',
}
const COLORS_DARK = {
  node: '#818cf8',
  concept: '#38bdf8',
  entity: '#fbbf24',
  source: '#64748b',
  hover: '#e0e7ff',
  label: '#e2e8f0',
  edge: 'rgba(129,140,248,0.2)',
  edgeHover: 'rgba(129,140,248,0.6)',
}

// Label gating: only nodes with degree >= this get a persistent label visible at normal zoom
const HUB_DEGREE_THRESHOLD = 4
// Degree ceiling for size mapping — nodes above this get the maximum size.
// sizeDegree = Math.min(degree, DEGREE_CEIL) is stored in node data to prevent mapData extrapolation.
// The raw degree is preserved separately for hub detection (>= HUB_DEGREE_THRESHOLD).
const DEGREE_CEIL = 20
// Wiki-node size range (px)
const NODE_SIZE_MIN = 12
const NODE_SIZE_MAX = 48
// Source-node size range: smaller because sources are semantic leaf nodes
const SOURCE_SIZE_MIN = 7
const SOURCE_SIZE_MAX = 22
// Interaction style constants — extracted to avoid magic numbers scattered across buildStyle
const FADED_OPACITY = 0.12
const HIGHLIGHT_EDGE_WIDTH = 2

function buildStyle(dark: boolean): cytoscape.StylesheetStyle[] {
  const C = dark ? COLORS_DARK : COLORS_LIGHT
  // High-opacity edge colors: the original visibility issue in dark mode
  const edgeColor = dark ? 'rgba(148,163,184,0.5)' : 'rgba(100,116,139,0.45)'
  // cites edges use an amber tint and dashed line to distinguish them from links_to
  const citesColor = dark ? 'rgba(251,191,36,0.4)' : 'rgba(245,158,11,0.38)'
  return [
    {
      selector: 'node',
      style: {
        'background-color': C.node,
        // No label by default — only hubs get persistent labels (selector below)
        label: '',
        color: C.label,
        'font-size': 10,
        'text-valign': 'bottom',
        'text-halign': 'center',
        'text-margin-y': 4,
        // Size scaled by sizeDegree (clamped): isolated nodes stay small, hubs grow without
        // the extrapolation that mapData would otherwise apply to raw degree > DEGREE_CEIL
        width: `mapData(sizeDegree, 0, ${DEGREE_CEIL}, ${NODE_SIZE_MIN}, ${NODE_SIZE_MAX})`,
        height: `mapData(sizeDegree, 0, ${DEGREE_CEIL}, ${NODE_SIZE_MIN}, ${NODE_SIZE_MAX})`,
      } as cytoscape.Css.Node,
    },
    {
      // Hub nodes show their label; min-zoomed-font-size suppresses tiny text when zoomed far out
      selector: `node[degree >= ${HUB_DEGREE_THRESHOLD}]`,
      style: {
        label: 'data(label)',
        'min-zoomed-font-size': 7,
      } as cytoscape.Css.Node,
    },
    {
      selector: 'node[category = "concept"]',
      style: { 'background-color': C.concept } as cytoscape.Css.Node,
    },
    {
      selector: 'node[category = "entity"]',
      style: { 'background-color': C.entity } as cytoscape.Css.Node,
    },
    {
      selector: 'node[category = "source"]',
      style: {
        'background-color': C.source,
        // Smaller range keeps source nodes visually subordinate to wiki nodes
        width: `mapData(sizeDegree, 0, ${DEGREE_CEIL}, ${SOURCE_SIZE_MIN}, ${SOURCE_SIZE_MAX})`,
        height: `mapData(sizeDegree, 0, ${DEGREE_CEIL}, ${SOURCE_SIZE_MIN}, ${SOURCE_SIZE_MAX})`,
      } as cytoscape.Css.Node,
    },
    {
      selector: 'edge',
      style: {
        'line-color': edgeColor,
        'target-arrow-color': edgeColor,
        'target-arrow-shape': 'triangle',
        'curve-style': 'bezier',
        width: 1.3,
      } as cytoscape.Css.Edge,
    },
    {
      // cites: dashed amber line — visually distinct from solid links_to
      selector: 'edge[type = "cites"]',
      style: {
        'line-color': citesColor,
        'target-arrow-color': citesColor,
        'line-style': 'dashed',
      } as cytoscape.Css.Edge,
    },
    // --- Interaction state classes ---
    {
      // Faded: elements outside the hovered node's neighborhood recede to near-invisible
      selector: 'node.faded, edge.faded',
      style: { opacity: FADED_OPACITY } as cytoscape.Css.Node,
    },
    {
      // Highlighted node: the hovered node and its direct neighbors stay prominent.
      // Also forces the label even on non-hub nodes while hovered.
      selector: 'node.highlight',
      style: {
        opacity: 1,
        label: 'data(label)',
        'min-zoomed-font-size': 7,
      } as cytoscape.Css.Node,
    },
    {
      // Highlighted edge: edges within the hovered neighborhood stay visible and slightly thicker
      selector: 'edge.highlight',
      style: {
        opacity: 1,
        width: HIGHLIGHT_EDGE_WIDTH,
      } as cytoscape.Css.Edge,
    },
  ]
}

export function GraphViewer({ kbId, focusNodeId, onNavigateToDoc }: Props) {
  const containerRef = React.useRef<HTMLDivElement>(null)
  const cyRef = React.useRef<cytoscape.Core | null>(null)

  // Callback ref: state is set when the Cytoscape container div appears in the DOM.
  // This triggers the mount effect reliably, decoupled from dimension changes.
  const [cyContainer, setCyContainer] = React.useState<HTMLDivElement | null>(null)
  const cyContainerCallbackRef = React.useCallback((el: HTMLDivElement | null) => {
    setCyContainer(el)
  }, [])

  // Keep the navigation callback in a ref so the tap handler always uses the latest version
  // without needing to be in the mount effect's deps (which would destroy+recreate the graph
  // on every parent render that passes a new function reference).
  const onNavigateRef = React.useRef(onNavigateToDoc)
  onNavigateRef.current = onNavigateToDoc

  const [graphData, setGraphData] = React.useState<GraphData | null>(null)
  const [loading, setLoading] = React.useState(true)
  const [rebuilding, setRebuilding] = React.useState(false)
  const [error, setError] = React.useState(false)
  const [hoverNodeState, setHoverNodeState] = React.useState<GraphNode | null>(null)
  const [mousePos, setMousePos] = React.useState({ x: 0, y: 0 })
  const [dimensions, setDimensions] = React.useState({ width: 0, height: 0 })
  const [showSources, setShowSources] = React.useState(false)
  const [showInfo, setShowInfo] = React.useState(false)
  const [isDark, setIsDark] = React.useState(false)
  const isDarkRef = React.useRef(false)

  React.useEffect(() => {
    const update = () => {
      const dark = document.documentElement.classList.contains('dark')
      isDarkRef.current = dark
      setIsDark(dark)
      // Hotswap: recolor the existing instance without destroying and recreating it
      cyRef.current?.style(buildStyle(dark))
    }
    update()
    const observer = new MutationObserver(update)
    observer.observe(document.documentElement, { attributeFilter: ['class'] })
    return () => observer.disconnect()
  }, [])

  const fetchGraph = React.useCallback(() => {
    setLoading(true)
    setError(false)
    apiFetch<{ nodes: GraphNode[]; edges: GraphEdge[] }>(
      `/v1/knowledge-bases/${kbId}/graph`,
    )
      .then(setGraphData)
      .catch(() => setError(true))
      .finally(() => setLoading(false))
  }, [kbId])

  React.useEffect(() => { fetchGraph() }, [fetchGraph])

  // Always track container size — ref is always mounted
  React.useEffect(() => {
    const el = containerRef.current
    if (!el) return
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const { width, height } = entry.contentRect
        if (width > 0 && height > 0) {
          setDimensions({ width, height })
        }
      }
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const handleRebuild = React.useCallback(async () => {
    if (rebuilding) return
    setRebuilding(true)
    try {
      const res = await apiFetch<{ citations: number; links: number }>(
        `/v1/knowledge-bases/${kbId}/graph/rebuild`,
        { method: 'POST' },
      )
      const total = res.citations + res.links
      if (total === 0) {
        toast.info('No citations or cross-references found')
      } else {
        toast.success(`${res.citations} citation${res.citations !== 1 ? 's' : ''}, ${res.links} cross-reference${res.links !== 1 ? 's' : ''}`)
      }
      fetchGraph()
    } catch {
      toast.error('Failed to rebuild references')
    } finally {
      setRebuilding(false)
    }
  }, [kbId, rebuilding, fetchGraph])

  // Map graph data to Cytoscape elements (replaces forceGraphData)
  const { cytoscapeElements, hasNodes, hasEdges } = React.useMemo(() => {
    if (!graphData) return { cytoscapeElements: [] as cytoscape.ElementDefinition[], hasNodes: false, hasEdges: false }

    let relevantNodes = graphData.nodes
    let relevantEdges = graphData.edges

    // Local graph mode: show only the focus node's neighborhood
    if (focusNodeId) {
      const neighborIds = new Set<string>([focusNodeId])
      for (const e of graphData.edges) {
        if (e.source === focusNodeId) neighborIds.add(e.target)
        if (e.target === focusNodeId) neighborIds.add(e.source)
      }
      relevantNodes = graphData.nodes.filter((n) => neighborIds.has(n.id))
      relevantEdges = graphData.edges.filter(
        (e) => neighborIds.has(e.source) && neighborIds.has(e.target),
      )
    } else {
      // Global mode: optionally hide sources
      if (!showSources) {
        relevantNodes = relevantNodes.filter((n) => n.source_kind === 'wiki')
        relevantEdges = relevantEdges.filter((e) => e.type === 'links_to')
      }
    }

    const nodeIds = new Set(relevantNodes.map((n) => n.id))

    // Final set of visible edges: both endpoints must exist in the visible node set.
    // Computed before node mapping so degree reflects only what is actually rendered.
    const visibleEdges = relevantEdges.filter(
      (e) => nodeIds.has(e.source) && nodeIds.has(e.target),
    )

    // Degree from visible edges only: a node whose sole edges were filtered out
    // (e.g. a cites-only wiki node when showSources=false) gets degree 0 and therefore
    // no hub label and no hub size — a visually isolated node never appears as a hub.
    const localDegree = new Map<string, number>()
    for (const e of visibleEdges) {
      localDegree.set(e.source, (localDegree.get(e.source) ?? 0) + 1)
      localDegree.set(e.target, (localDegree.get(e.target) ?? 0) + 1)
    }

    const nodeEls: cytoscape.ElementDefinition[] = relevantNodes.map((n) => {
      const p = (n.path || '').toLowerCase()
      const category: 'source' | 'concept' | 'entity' | 'page' =
        n.source_kind !== 'wiki' ? 'source'
        : p.includes('concepts/') ? 'concept'
        : p.includes('entities/') ? 'entity'
        : 'page'
      const degree = localDegree.get(n.id) ?? 0
      // sizeDegree: clamped degree for mapData — prevents nodes above DEGREE_CEIL from
      // growing beyond NODE_SIZE_MAX. The raw degree is kept for hub gating (>= HUB_DEGREE_THRESHOLD).
      const sizeDegree = Math.min(degree, DEGREE_CEIL)
      return {
        data: {
          id: n.id,
          label: n.title,
          category,
          degree,
          sizeDegree,
          path: n.path,
          file_type: n.file_type,
          description: n.description ?? null,
          source_kind: n.source_kind,
          tags: n.tags ?? [],
        },
      }
    })

    const edgeEls: cytoscape.ElementDefinition[] = visibleEdges
      .map((e) => ({
        data: {
          // Include page in the id: two cites A→B with different pages would otherwise collide
          // and Cytoscape silently discards the duplicate
          id: `${e.source}->${e.target}:${e.type}:${e.page ?? 0}`,
          source: e.source,
          target: e.target,
          type: e.type,
        },
      }))

    return {
      cytoscapeElements: [...nodeEls, ...edgeEls],
      hasNodes: nodeEls.length > 0,
      hasEdges: edgeEls.length > 0,
    }
  }, [graphData, showSources, focusNodeId])

  // Mount Cytoscape when elements and the container div are ready.
  // cyContainer is set via a callback ref, so this effect fires reliably when the div appears
  // in the DOM — not on dimension changes (resize is handled by a separate effect below).
  React.useEffect(() => {
    if (!cytoscapeElements.length || !cyContainer) return

    // Destroy any previous instance before creating a new one
    cyRef.current?.destroy()
    const cy = cytoscape({
      container: cyContainer,
      elements: cytoscapeElements,
      style: buildStyle(isDarkRef.current),
      // Layout is run separately below so we can register layoutstop for cy.fit()
    })
    cyRef.current = cy

    // Run fcose with separation parameters; fit all elements after layout completes
    const layout = cy.layout({
      name: 'fcose',
      animate: false,
      nodeDimensionsIncludeLabels: true,
      nodeRepulsion: 8000,
      idealEdgeLength: 100,
      nodeSeparation: 75,
      packComponents: true,
      quality: 'default',
    } as cytoscape.LayoutOptions)
    layout.on('layoutstop', () => cy.fit())
    layout.run()

    // --- Interaction handlers ---

    // Hover: highlight the hovered node and its direct neighborhood; fade everything else.
    // node.neighborhood() returns adjacent nodes + their connecting edges — both get .highlight.
    cy.on('mouseover', 'node', (evt) => {
      const node = evt.target
      const neighborhood = node.neighborhood()
      cy.elements().not(neighborhood).not(node).addClass('faded')
      node.addClass('highlight')
      neighborhood.addClass('highlight')

      const d = node.data()
      setHoverNodeState({
        id: node.id(),
        title: d.label as string,
        description: (d.description as string | null | undefined) ?? null,
        path: d.path as string,
        file_type: d.file_type as string,
        source_kind: d.source_kind as 'wiki' | 'source' | 'asset',
        tags: d.tags as string[] | undefined,
      })
    })

    cy.on('mouseout', 'node', () => {
      cy.elements().removeClass('faded highlight')
      setHoverNodeState(null)
    })

    // Tap (click / touch) on a node: navigate to the corresponding document
    cy.on('tap', 'node', (evt) => {
      const node = evt.target
      // onNavigateRef holds the latest prop value without putting it in mount deps
      onNavigateRef.current?.(node.id(), node.data('source_kind') as string)
    })

    return () => {
      cy.destroy()
      cyRef.current = null
      // Clear stale tooltip: if the pointer was over a node when Sources/focus changed,
      // the mouseout handler never fires on the destroyed instance.
      setHoverNodeState(null)
    }
    // isDarkRef.current intentionally not in deps: dark/light handled via cy.style() hotswap
    // onNavigateRef.current intentionally not in deps: ref mutation is not reactive
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cytoscapeElements, cyContainer])

  // Resize effect: propagates container size changes to the existing Cytoscape instance
  // without destroying and recreating it. Decoupled from the mount effect so that
  // a window resize never re-runs the full layout (fix for MENOR#4 from T1).
  React.useEffect(() => {
    if (!cyRef.current) return
    cyRef.current.resize()
    cyRef.current.fit()
  }, [dimensions])

  const handleMouseMove = React.useCallback((e: React.MouseEvent) => {
    const rect = containerRef.current?.getBoundingClientRect()
    if (rect) setMousePos({ x: e.clientX - rect.left, y: e.clientY - rect.top })
  }, [])

  const ready = !loading && !error && graphData && hasNodes && hasEdges && dimensions.width > 0

  // Determine overlay content for non-graph states
  let overlay: React.ReactNode = null
  if (loading) {
    overlay = <Loader2 className="size-5 animate-spin text-muted-foreground" />
  } else if (error || !graphData) {
    overlay = <p className="text-sm text-muted-foreground">Failed to load graph data</p>
  } else if (!hasNodes) {
    overlay = <p className="text-sm text-muted-foreground">No documents to visualize yet</p>
  } else if (!hasEdges) {
    overlay = (
      <div className="flex flex-col items-center gap-3">
        <p className="text-sm text-muted-foreground text-center max-w-xs">
          {graphData.nodes.length} document{graphData.nodes.length !== 1 ? 's' : ''} found, but no
          references have been indexed yet.
        </p>
        <button
          onClick={handleRebuild}
          disabled={rebuilding}
          className="inline-flex items-center gap-2 rounded-full border border-border px-4 py-1.5 text-xs font-medium hover:bg-accent transition-colors cursor-pointer disabled:opacity-50"
        >
          <RefreshCw className={`size-3 ${rebuilding ? 'animate-spin' : ''}`} />
          {rebuilding ? 'Building...' : 'Build references'}
        </button>
        <p className="text-[11px] text-muted-foreground/50 text-center max-w-xs">
          Parses wiki pages for citations and cross-references
        </p>
      </div>
    )
  }

  return (
    <div ref={containerRef} className="h-full w-full bg-background relative" onMouseMove={handleMouseMove}>
      {overlay ? (
        <div className="absolute inset-0 flex items-center justify-center">{overlay}</div>
      ) : ready ? (
        <>
          {/* Cytoscape canvas container — fills the full graph area.
              Must use h-full/w-full (not absolute inset-0): Cytoscape overrides the
              container's position to 'relative' on init, which collapses inset-0 to
              height 0. An explicit height resolves against the sized parent instead. */}
          <div ref={cyContainerCallbackRef} className="h-full w-full" />

          {/* Info panel — top-left; does not overlap controls (top-right) or legend (bottom-left) */}
          <div className="absolute top-3 left-3 z-10">
            <button
              onClick={() => setShowInfo((s) => !s)}
              className="flex items-center gap-1.5 text-[10px] text-muted-foreground bg-background/80 backdrop-blur-sm px-3 py-1.5 rounded-md border border-border hover:text-foreground transition-colors cursor-pointer"
              title="What is this graph?"
            >
              <Info className="size-3" />
              What is this?
            </button>
            {showInfo && (
              <div className="mt-1.5 bg-background/80 backdrop-blur-sm border border-border rounded-md px-3 py-2.5 text-[11px] text-muted-foreground max-w-64">
                <p className="font-medium text-foreground mb-1.5">Knowledge graph</p>
                <p className="mb-2 leading-relaxed">
                  Nodes are wiki pages and source documents. Edges show how they relate.
                </p>
                <div className="flex flex-col gap-1 mb-2">
                  <div className="flex items-start gap-1.5">
                    <span className="font-medium text-foreground shrink-0">links_to</span>
                    <span>— internal link between wiki pages (the concept web)</span>
                  </div>
                  <div className="flex items-start gap-1.5">
                    <span className="font-medium text-foreground shrink-0">cites</span>
                    <span className="italic text-amber-600 dark:text-amber-400 shrink-0">dashed</span>
                    <span>— a page citing a source document (traceability to the original material)</span>
                  </div>
                </div>
                <p className="leading-relaxed">
                  Navigate between concepts, trace where claims come from, and spot orphaned pages.
                </p>
              </div>
            )}
          </div>

          {/* Controls */}
          <div className="absolute top-3 right-3 flex items-center gap-3 text-[10px] text-muted-foreground bg-background/80 backdrop-blur-sm px-3 py-1.5 rounded-md border border-border">
            <button
              onClick={() => setShowSources((s) => !s)}
              className={`cursor-pointer transition-colors ${showSources ? 'text-foreground' : 'text-muted-foreground/40 hover:text-muted-foreground'}`}
              title={showSources ? 'Hide sources' : 'Show sources'}
            >
              Sources
            </button>
            <span className="text-muted-foreground/20">|</span>
            <button
              onClick={handleRebuild}
              disabled={rebuilding}
              className="flex items-center gap-1 hover:text-foreground transition-colors cursor-pointer disabled:opacity-50"
              title="Rebuild references"
            >
              <RefreshCw className={`size-2.5 ${rebuilding ? 'animate-spin' : ''}`} />
              {rebuilding ? 'Building...' : 'Rebuild'}
            </button>
          </div>

          {/* Legend */}
          <div className="absolute bottom-3 left-3 flex flex-col gap-1 bg-background/80 backdrop-blur-sm border border-border rounded-md px-3 py-2 text-[10px] text-muted-foreground">
            {([
              ['Page', isDark ? COLORS_DARK.node : COLORS_LIGHT.node],
              ['Concept', isDark ? COLORS_DARK.concept : COLORS_LIGHT.concept],
              ['Entity', isDark ? COLORS_DARK.entity : COLORS_LIGHT.entity],
              ['Source', isDark ? COLORS_DARK.source : COLORS_LIGHT.source],
            ] as [string, string][]).map(([label, color]) => (
              <div key={label} className="flex items-center gap-1.5">
                <span className="size-2 rounded-full shrink-0" style={{ backgroundColor: color }} />
                {label}
              </div>
            ))}
          </div>

          {/* Hover tooltip — follows cursor; fed by cy mouseover/mouseout handlers */}
          {hoverNodeState && (() => {
            const p = hoverNodeState.path.toLowerCase()
            const category = hoverNodeState.source_kind !== 'wiki'
              ? 'Source'
              : p.includes('concepts/') ? 'Concept'
              : p.includes('entities/') ? 'Entity'
              : 'Page'
            return (
              <div
                className="absolute text-xs bg-background/95 backdrop-blur-sm border border-border rounded-md px-3 py-2 pointer-events-none max-w-72 z-10"
                style={{ left: mousePos.x + 14, top: mousePos.y - 10 }}
              >
                <p className="font-medium">{hoverNodeState.title}</p>
                {hoverNodeState.description && (
                  <p className="text-muted-foreground mt-0.5 line-clamp-2">{hoverNodeState.description}</p>
                )}
                <p className="text-muted-foreground/50 mt-0.5">{category}</p>
                {hoverNodeState.tags && hoverNodeState.tags.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-1.5">
                    {hoverNodeState.tags.slice(0, 4).map((tag) => (
                      <span key={tag} className="text-[9px] bg-muted px-1.5 py-0.5 rounded text-muted-foreground/50">{tag}</span>
                    ))}
                  </div>
                )}
              </div>
            )
          })()}
        </>
      ) : null}
    </div>
  )
}

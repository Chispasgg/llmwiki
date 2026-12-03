'use client'

import * as React from 'react'
import { Loader2, ArrowLeft, CheckCircle, XCircle, RefreshCw } from 'lucide-react'
import { apiFetch } from '@/lib/api'
import { toast } from 'sonner'
import { cn } from '@/lib/utils'
import type { CurationProposalSummary, CurationProposal, CurationHunk } from '@/lib/types'

interface Props {
  kbId: string
  /** Callback invocado con el nº de propuestas pendientes tras cada carga. */
  onCountChange?: (count: number) => void
}

// ── Renderizador de hunk individual ──────────────────────────────────────────

function HunkView({ hunk }: { hunk: CurationHunk }) {
  return (
    <div className="rounded-md border border-border overflow-hidden text-xs font-mono my-2">
      <div className="bg-muted px-3 py-1 text-muted-foreground text-[11px] font-sans">
        {hunk.category}
      </div>
      {hunk.old_text && (
        <pre className="bg-red-50 dark:bg-red-950/20 px-3 py-2 text-red-800 dark:text-red-300 whitespace-pre-wrap break-words border-b border-red-200 dark:border-red-900/50">
          {hunk.old_text.split('\n').map((line, i) => (
            <span key={i} className="block">{'- '}{line}</span>
          ))}
        </pre>
      )}
      {hunk.new_text && (
        <pre className="bg-green-50 dark:bg-green-950/20 px-3 py-2 text-green-800 dark:text-green-300 whitespace-pre-wrap break-words">
          {hunk.new_text.split('\n').map((line, i) => (
            <span key={i} className="block">{'+ '}{line}</span>
          ))}
        </pre>
      )}
    </div>
  )
}

// ── Vista de detalle ─────────────────────────────────────────────────────────

interface DetailViewProps {
  proposal: CurationProposal
  actioning: boolean
  onApprove: () => void
  onReject: () => void
  onBack: () => void
}

function ProposalDetailView({ proposal, actioning, onApprove, onReject, onBack }: DetailViewProps) {
  return (
    <div className="flex flex-col h-full">
      {/* Cabecera */}
      <div className="flex items-center gap-2 px-4 py-2 border-b border-border shrink-0">
        <button
          onClick={onBack}
          className="p-1 rounded-md hover:bg-accent text-muted-foreground cursor-pointer transition-colors"
          aria-label="Volver al listado"
        >
          <ArrowLeft className="size-4" />
        </button>
        <div className="flex-1 min-w-0">
          <span className="text-sm font-medium truncate block">{proposal.category ?? 'Propuesta'}</span>
          <span className="text-xs text-muted-foreground">
            {new Date(proposal.created_at).toLocaleString('es-ES', { dateStyle: 'medium', timeStyle: 'short' })}
          </span>
        </div>
        {proposal.status === 'pending' && (
          <div className="flex items-center gap-2">
            <button
              onClick={onReject}
              disabled={actioning}
              className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium border border-border text-muted-foreground hover:bg-destructive/10 hover:text-destructive hover:border-destructive/40 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <XCircle className="size-3.5" />
              Rechazar
            </button>
            <button
              onClick={onApprove}
              disabled={actioning}
              className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium bg-foreground text-background hover:opacity-90 transition-opacity cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <CheckCircle className="size-3.5" />
              Aprobar
            </button>
          </div>
        )}
        {proposal.status !== 'pending' && (
          <StatusBadge status={proposal.status} />
        )}
      </div>

      {/* Contenido desplazable */}
      <div className="flex-1 min-h-0 overflow-y-auto px-4 py-3 space-y-4">
        {/* Razonamiento */}
        {proposal.rationale && (
          <section>
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide mb-1.5">
              Razonamiento del curador
            </h3>
            <p className="text-sm text-foreground leading-relaxed whitespace-pre-wrap">
              {proposal.rationale}
            </p>
          </section>
        )}

        {/* Diff por hunks */}
        {proposal.hunks.length > 0 && (
          <section>
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide mb-1.5">
              Cambios propuestos ({proposal.hunks.length} bloque{proposal.hunks.length !== 1 ? 's' : ''})
            </h3>
            {proposal.hunks.map((h, i) => (
              <HunkView key={i} hunk={h} />
            ))}
          </section>
        )}

        {/* Metadatos */}
        <section className="pt-2 border-t border-border">
          <dl className="space-y-1 text-xs text-muted-foreground">
            {proposal.provider && (
              <div className="flex gap-2">
                <dt className="font-medium">Proveedor:</dt>
                <dd>{proposal.provider}{proposal.model ? ` / ${proposal.model}` : ''}</dd>
              </div>
            )}
            {proposal.base_version != null && (
              <div className="flex gap-2">
                <dt className="font-medium">Versión base:</dt>
                <dd>{proposal.base_version}</dd>
              </div>
            )}
          </dl>
        </section>
      </div>
    </div>
  )
}

// ── Badge de estado ───────────────────────────────────────────────────────────

function StatusBadge({ status }: { status: string }) {
  const styles: Record<string, string> = {
    pending:  'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400',
    approved: 'bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-400',
    rejected: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400',
    applied:  'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400',
    stale:    'bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400',
  }
  const labels: Record<string, string> = {
    pending:  'Pendiente',
    approved: 'Aprobada',
    rejected: 'Rechazada',
    applied:  'Aplicada',
    stale:    'Obsoleta',
  }
  return (
    <span className={cn(
      'inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium',
      styles[status] ?? 'bg-muted text-muted-foreground',
    )}>
      {labels[status] ?? status}
    </span>
  )
}

// ── Vista de listado ──────────────────────────────────────────────────────────

interface ListViewProps {
  proposals: CurationProposalSummary[]
  onSelect: (id: string) => void
  onBacklog: () => void
  backlogging: boolean
}

function ProposalListView({ proposals, onSelect, onBacklog, backlogging }: ListViewProps) {
  if (proposals.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center h-full gap-3 px-6 text-center">
        <CheckCircle className="size-8 text-muted-foreground/20" />
        <div>
          <p className="text-sm font-medium">Sin propuestas pendientes</p>
          <p className="text-xs text-muted-foreground mt-0.5">
            El curador no ha generado propuestas de cambio para esta wiki.
          </p>
        </div>
        <button
          onClick={onBacklog}
          disabled={backlogging}
          className="inline-flex items-center gap-1.5 mt-2 px-3 py-1.5 text-xs font-medium rounded-md border border-border text-muted-foreground hover:bg-accent hover:text-foreground transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
        >
          <RefreshCw className={cn('size-3.5', backlogging && 'animate-spin')} />
          {backlogging ? 'Encolando...' : 'Curar backlog'}
        </button>
      </div>
    )
  }

  return (
    <div className="flex flex-col h-full">
      <div className="flex items-center justify-between px-4 py-2 border-b border-border shrink-0">
        <span className="text-sm font-medium">
          {proposals.filter(p => p.status === 'pending').length} pendiente{proposals.filter(p => p.status === 'pending').length !== 1 ? 's' : ''}
        </span>
        <button
          onClick={onBacklog}
          disabled={backlogging}
          className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs rounded-md text-muted-foreground hover:bg-accent hover:text-foreground transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          title="Encolar backlog para re-procesar todos los documentos"
        >
          <RefreshCw className={cn('size-3', backlogging && 'animate-spin')} />
          {backlogging ? 'Encolando...' : 'Curar backlog'}
        </button>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-border">
        {proposals.map((p) => (
          <button
            key={p.id}
            onClick={() => onSelect(p.id)}
            className="w-full text-left px-4 py-3 hover:bg-accent/50 transition-colors cursor-pointer"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium truncate">{p.category ?? 'Sin categoría'}</p>
                {p.rationale && (
                  <p className="text-xs text-muted-foreground mt-0.5 line-clamp-2">
                    {p.rationale}
                  </p>
                )}
                <p className="text-[11px] text-muted-foreground/70 mt-1">
                  {new Date(p.created_at).toLocaleString('es-ES', { dateStyle: 'short', timeStyle: 'short' })}
                </p>
              </div>
              <StatusBadge status={p.status} />
            </div>
          </button>
        ))}
      </div>
    </div>
  )
}

// ── Componente principal ──────────────────────────────────────────────────────

export function CurationPanel({ kbId, onCountChange }: Props) {
  const [proposals, setProposals] = React.useState<CurationProposalSummary[]>([])
  const [loadingList, setLoadingList] = React.useState(true)
  const [selectedId, setSelectedId] = React.useState<string | null>(null)
  const [detail, setDetail] = React.useState<CurationProposal | null>(null)
  const [loadingDetail, setLoadingDetail] = React.useState(false)
  const [actioning, setActioning] = React.useState(false)
  const [backlogging, setBacklogging] = React.useState(false)

  // Carga del listado
  const loadProposals = React.useCallback(async () => {
    setLoadingList(true)
    try {
      const rows = await apiFetch<CurationProposalSummary[]>(`/v1/kb/${kbId}/proposals`)
      setProposals(rows)
      onCountChange?.(rows.filter(r => r.status === 'pending').length)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Error al cargar propuestas')
    } finally {
      setLoadingList(false)
    }
  }, [kbId, onCountChange])

  React.useEffect(() => { void loadProposals() }, [loadProposals])

  // Carga del detalle al seleccionar
  React.useEffect(() => {
    if (!selectedId) { setDetail(null); return }
    let cancelled = false
    setLoadingDetail(true)
    apiFetch<CurationProposal>(`/v1/proposals/${selectedId}`)
      .then((d) => { if (!cancelled) setDetail(d) })
      .catch((err) => {
        if (!cancelled) toast.error(err instanceof Error ? err.message : 'Error al cargar detalle')
      })
      .finally(() => { if (!cancelled) setLoadingDetail(false) })
    return () => { cancelled = true }
  }, [selectedId])

  const handleApprove = async () => {
    if (!selectedId) return
    setActioning(true)
    try {
      await apiFetch(`/v1/proposals/${selectedId}/approve`, { method: 'POST' })
      toast.success('Propuesta aprobada')
      setSelectedId(null)
      await loadProposals()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Error al aprobar')
    } finally {
      setActioning(false)
    }
  }

  const handleReject = async () => {
    if (!selectedId) return
    setActioning(true)
    try {
      await apiFetch(`/v1/proposals/${selectedId}/reject`, { method: 'POST' })
      toast.success('Propuesta rechazada')
      setSelectedId(null)
      await loadProposals()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Error al rechazar')
    } finally {
      setActioning(false)
    }
  }

  const handleBacklog = async () => {
    setBacklogging(true)
    try {
      await apiFetch(`/v1/kb/${kbId}/curate-backlog`, { method: 'POST' })
      toast.success('Backlog encolado — el curador reprocesará todos los documentos en la próxima ejecución')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Error al encolar backlog')
    } finally {
      setBacklogging(false)
    }
  }

  if (loadingList) {
    return (
      <div className="flex items-center justify-center h-full">
        <Loader2 className="size-5 animate-spin text-muted-foreground" />
      </div>
    )
  }

  if (selectedId) {
    if (loadingDetail || !detail) {
      return (
        <div className="flex items-center justify-center h-full">
          <Loader2 className="size-5 animate-spin text-muted-foreground" />
        </div>
      )
    }
    return (
      <ProposalDetailView
        proposal={detail}
        actioning={actioning}
        onApprove={handleApprove}
        onReject={handleReject}
        onBack={() => setSelectedId(null)}
      />
    )
  }

  return (
    <ProposalListView
      proposals={proposals}
      onSelect={setSelectedId}
      onBacklog={handleBacklog}
      backlogging={backlogging}
    />
  )
}

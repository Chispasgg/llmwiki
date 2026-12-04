'use client'

import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { apiFetch } from '@/lib/api'
import type {
  CuratorSettings,
  CuratorProvidersCatalog,
  CuratorProviderSpec,
  CuratorStatus,
} from '@/lib/types'

const field =
  'w-full rounded-md border border-input bg-background px-3 py-2 text-sm'

/** Formatea un string de fecha en 'es-ES'; devuelve '—' si la cadena no es una fecha válida. */
function formatDate(v: string): string {
  const d = new Date(v)
  return !isNaN(d.getTime())
    ? d.toLocaleString('es-ES', { dateStyle: 'medium', timeStyle: 'short' })
    : '—'
}

export default function AdminCuratorPage() {
  const [catalog, setCatalog] = useState<CuratorProvidersCatalog | null>(null)
  const [settings, setSettings] = useState<CuratorSettings | null>(null)
  const [status, setStatus] = useState<CuratorStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [detectingModels, setDetectingModels] = useState(false)
  const [availableModels, setAvailableModels] = useState<string[]>([])

  // Campos del formulario
  const [enabled, setEnabled] = useState(false)
  const [intervalMinutes, setIntervalMinutes] = useState(120)
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  // api_key es write-only: nunca se muestra el valor actual
  const [apiKey, setApiKey] = useState('')
  const [params, setParams] = useState<Record<string, number>>({})

  useEffect(() => {
    const loadAll = async () => {
      const [catalogResult, settingsResult, statusResult] = await Promise.allSettled([
        apiFetch<CuratorProvidersCatalog>('/v1/curator/providers'),
        apiFetch<CuratorSettings>('/v1/curator/settings'),
        apiFetch<CuratorStatus>('/v1/curator/status'),
      ])

      if (catalogResult.status === 'fulfilled') {
        setCatalog(catalogResult.value)
      } else {
        const err = catalogResult.reason
        toast.error(
          err instanceof Error ? err.message : 'Error al cargar el catálogo de proveedores',
        )
      }

      if (settingsResult.status === 'fulfilled') {
        const data = settingsResult.value
        setSettings(data)
        setEnabled(data.enabled)
        setIntervalMinutes(data.interval_minutes)
        setProvider(data.provider ?? '')
        setModel(data.model ?? '')
        setBaseUrl(data.base_url ?? '')
        setParams(data.params ?? {})
        // apiKey se deja vacío — el valor actual nunca se expone
      } else {
        const err = settingsResult.reason
        // 404 significa que no hay fila configurada todavía; lo tratamos como defaults
        if (!(err instanceof Error && err.message.includes('404'))) {
          toast.error(
            err instanceof Error ? err.message : 'Error al cargar ajustes del curador',
          )
        }
      }

      // Si falla (p.ej. no es superadmin), el panel simplemente no se muestra
      if (statusResult.status === 'fulfilled') {
        setStatus(statusResult.value)
      }

      setLoading(false)
    }

    loadAll()
  }, [])

  // Al cambiar de proveedor: precargar base_url, limpiar api_key,
  // reiniciar params a los defaults del nuevo esquema y borrar modelos detectados.
  const handleProviderChange = (newProvider: string) => {
    setProvider(newProvider)
    setAvailableModels([])
    setApiKey('')

    if (!catalog || !newProvider) return

    const spec: CuratorProviderSpec | undefined = catalog.providers[newProvider]
    if (!spec) return

    setBaseUrl(spec.base_url_default)

    const defaultParams: Record<string, number> = {}
    for (const p of spec.params) {
      defaultParams[p.name] = p.default
    }
    setParams(defaultParams)
  }

  const handleDetectModels = async () => {
    if (!provider) {
      toast.error('Selecciona un proveedor primero')
      return
    }

    setDetectingModels(true)
    try {
      const body: Record<string, unknown> = { provider, base_url: baseUrl }
      if (apiKey.trim()) body.api_key = apiKey.trim()

      const data = await apiFetch<{ models: string[] }>('/v1/curator/models', {
        method: 'POST',
        body: JSON.stringify(body),
      })

      setAvailableModels(data.models)
      if (data.models.length === 0) {
        toast.warning('No se encontraron modelos disponibles en el proveedor')
      } else if (data.models.length > 0 && !data.models.includes(model)) {
        // Si el modelo guardado ya no existe, seleccionar el primero detectado
        setModel(data.models[0])
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Error al detectar modelos')
      // No bloqueamos: el usuario puede teclear el modelo a mano
      setAvailableModels([])
    } finally {
      setDetectingModels(false)
    }
  }

  const handleParamChange = (name: string, rawValue: string, type: 'float' | 'int') => {
    const numeric = type === 'int' ? Math.round(parseFloat(rawValue)) : parseFloat(rawValue)
    if (!isNaN(numeric)) {
      setParams((prev) => ({ ...prev, [name]: numeric }))
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const body: Record<string, unknown> = {
        enabled,
        interval_minutes: intervalMinutes,
        // Cadena vacía no es un Literal válido en el backend; enviar null en su lugar
        provider: provider || null,
        model: model.trim() || null,
        base_url: baseUrl.trim(),
        params,
      }
      // Solo enviar api_key si el usuario ha escrito algo
      if (apiKey.trim()) body.api_key = apiKey.trim()

      const updated = await apiFetch<CuratorSettings>('/v1/curator/settings', {
        method: 'PUT',
        body: JSON.stringify(body),
      })
      setSettings(updated)
      setEnabled(updated.enabled)
      setIntervalMinutes(updated.interval_minutes)
      setProvider(updated.provider ?? '')
      setModel(updated.model ?? '')
      setBaseUrl(updated.base_url ?? '')
      setParams(updated.params ?? {})
      setApiKey('') // limpiar tras guardar — write-only
      toast.success('Ajustes del curador guardados')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Error al guardar')
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return <p className="text-sm text-muted-foreground">Cargando ajustes del curador…</p>
  }

  const currentProviderSpec: CuratorProviderSpec | null =
    (catalog?.providers[provider]) ?? null

  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-xl font-bold">Curador de coherencia</h1>

      {/* ── Métricas de operación (solo lectura) ───────────────────────── */}
      {status && (
        <section className="rounded-lg border p-4 space-y-4">
          <h2 className="text-base font-semibold">Métricas de operación</h2>
          <dl className="grid grid-cols-3 gap-4 text-sm">
            <div>
              <dt className="text-muted-foreground">Última ejecución</dt>
              <dd className="font-medium mt-0.5">
                {status.last_run_at ? formatDate(status.last_run_at) : 'Nunca'}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Wikis revisadas</dt>
              <dd className="font-medium mt-0.5">{status.reviewed_wikis}</dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Wikis curadas</dt>
              <dd className="font-medium mt-0.5">{status.curated_wikis}</dd>
            </div>
          </dl>
        </section>
      )}

      {/* ── Estado del curador ─────────────────────────────────────────── */}
      <section className="rounded-lg border p-4 space-y-4">
        <h2 className="text-base font-semibold">Estado del curador</h2>

        <div className="flex items-center gap-3">
          <label className="relative inline-flex items-center cursor-pointer">
            <input
              type="checkbox"
              className="sr-only peer"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            <div className="w-10 h-5 bg-muted rounded-full peer peer-checked:bg-primary transition-colors" />
            <div className="absolute left-0.5 top-0.5 w-4 h-4 bg-white rounded-full shadow transition-transform peer-checked:translate-x-5" />
          </label>
          <span className="text-sm font-medium">
            {enabled ? 'Habilitado' : 'Deshabilitado'}
          </span>
        </div>

        <div className="space-y-1">
          <label className="text-sm font-medium" htmlFor="curator-interval">
            Intervalo entre pasadas (minutos)
          </label>
          <input
            id="curator-interval"
            type="number"
            min={1}
            value={intervalMinutes}
            onChange={(e) =>
              setIntervalMinutes(Math.max(1, parseInt(e.target.value, 10) || 120))
            }
            className={field}
          />
          <p className="text-xs text-muted-foreground">Por defecto: 120 min. El valor mínimo es 1.</p>
        </div>
      </section>

      {/* ── Proveedor LLM ──────────────────────────────────────────────── */}
      <section className="rounded-lg border p-4 space-y-4">
        <h2 className="text-base font-semibold">Proveedor LLM</h2>

        {/* Desplegable de plataforma — dirigido por el catálogo */}
        <div className="space-y-1">
          <label className="text-sm font-medium" htmlFor="curator-provider">
            Plataforma
          </label>
          <select
            id="curator-provider"
            value={provider}
            onChange={(e) => handleProviderChange(e.target.value)}
            className={field}
          >
            <option value="">— Selecciona un proveedor —</option>
            {catalog
              ? Object.entries(catalog.providers).map(([id, spec]) => (
                  <option key={id} value={id}>
                    {spec.label}
                  </option>
                ))
              : provider
                ? (
                  // Si el catálogo no cargó pero ya había un valor guardado, mostrarlo
                  <option value={provider}>{provider}</option>
                )
                : null}
          </select>
        </div>

        {/* Campos que solo aparecen cuando hay un proveedor seleccionado */}
        {provider && (
          <>
            <div className="space-y-1">
              <label className="text-sm font-medium" htmlFor="curator-base-url">
                Base URL
              </label>
              <input
                id="curator-base-url"
                type="url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                className={field}
              />
            </div>

            {/* API key — solo si el proveedor la necesita */}
            {currentProviderSpec?.needs_api_key && (
              <div className="space-y-1">
                <label className="text-sm font-medium" htmlFor="curator-api-key">
                  API Key{' '}
                  <span className="text-xs font-normal text-muted-foreground">
                    (solo escritura — el valor actual nunca se muestra)
                  </span>
                </label>
                <input
                  id="curator-api-key"
                  type="password"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="••••••••• (dejar vacío para no cambiar)"
                  autoComplete="new-password"
                  className={field}
                />
              </div>
            )}

            {/* Modelo: desplegable si hay modelos detectados, texto libre en caso contrario */}
            <div className="space-y-1">
              <div className="flex items-center justify-between">
                <label className="text-sm font-medium" htmlFor="curator-model">
                  Modelo
                </label>
                <button
                  type="button"
                  onClick={handleDetectModels}
                  disabled={detectingModels || !baseUrl.trim()}
                  className="rounded-md bg-secondary px-2 py-1 text-xs font-medium hover:opacity-80 disabled:opacity-50 cursor-pointer"
                >
                  {detectingModels ? 'Detectando…' : 'Detectar modelos'}
                </button>
              </div>
              {availableModels.length > 0 ? (
                <select
                  id="curator-model"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  className={field}
                >
                  <option value="">— Selecciona un modelo —</option>
                  {availableModels.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id="curator-model"
                  type="text"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="p.ej. llama3.2"
                  className={field}
                />
              )}
            </div>

            {/* Perillas de parámetros — solo si el proveedor tiene alguno */}
            {currentProviderSpec && currentProviderSpec.params.length > 0 && (
              <div className="space-y-3 pt-1">
                <h3 className="text-sm font-semibold">Parámetros del modelo</h3>
                {currentProviderSpec.params.map((paramSpec) => {
                  const value = params[paramSpec.name] ?? paramSpec.default
                  return (
                    <div key={paramSpec.name} className="space-y-1">
                      <div className="flex items-center justify-between">
                        <label
                          className="text-sm font-medium"
                          htmlFor={`param-${paramSpec.name}`}
                        >
                          {paramSpec.label}
                        </label>
                        <span className="text-xs tabular-nums text-muted-foreground">
                          {value}
                        </span>
                      </div>
                      <input
                        id={`param-${paramSpec.name}`}
                        type="range"
                        min={paramSpec.min}
                        max={paramSpec.max}
                        step={paramSpec.step}
                        value={value}
                        onChange={(e) =>
                          handleParamChange(paramSpec.name, e.target.value, paramSpec.type)
                        }
                        className="w-full accent-primary"
                      />
                      <div className="flex justify-between text-xs text-muted-foreground">
                        <span>{paramSpec.min}</span>
                        <span>{paramSpec.max}</span>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </>
        )}
      </section>

      {settings?.updated_at && (
        <p className="text-xs text-muted-foreground">
          Última modificación:{' '}
          {formatDate(settings.updated_at)}
          {settings.updated_by ? ` (uid: ${settings.updated_by})` : ''}
        </p>
      )}

      <div className="flex items-center gap-3 pt-2">
        <button
          type="button"
          onClick={handleSave}
          disabled={saving}
          className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50 cursor-pointer"
        >
          {saving ? 'Guardando…' : 'Guardar'}
        </button>
      </div>
    </div>
  )
}

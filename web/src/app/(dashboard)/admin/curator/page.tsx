'use client'

import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { apiFetch } from '@/lib/api'
import type { CuratorSettings } from '@/lib/types'

const field =
  'w-full rounded-md border border-input bg-background px-3 py-2 text-sm'

export default function AdminCuratorPage() {
  const [settings, setSettings] = useState<CuratorSettings | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)

  // Campos del formulario
  const [enabled, setEnabled] = useState(false)
  const [intervalMinutes, setIntervalMinutes] = useState(120)
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  // api_key es write-only: nunca se muestra el valor actual
  const [apiKey, setApiKey] = useState('')

  useEffect(() => {
    apiFetch<CuratorSettings>('/v1/curator/settings')
      .then((data) => {
        setSettings(data)
        setEnabled(data.enabled)
        setIntervalMinutes(data.interval_minutes)
        setProvider(data.provider ?? '')
        setModel(data.model ?? '')
        setBaseUrl(data.base_url ?? '')
        // apiKey se deja vacío — el valor actual nunca se expone
      })
      .catch((err) => {
        // 404 significa que la tabla existe pero no hay fila configurada (raro); lo tratamos como defaults
        if (!(err instanceof Error && err.message.includes('404'))) {
          toast.error(err instanceof Error ? err.message : 'Error al cargar ajustes del curador')
        }
      })
      .finally(() => setLoading(false))
  }, [])

  const handleSave = async () => {
    setSaving(true)
    try {
      const body: Record<string, unknown> = {
        enabled,
        interval_minutes: intervalMinutes,
      }
      if (provider.trim()) body.provider = provider.trim()
      if (model.trim()) body.model = model.trim()
      if (baseUrl.trim()) body.base_url = baseUrl.trim()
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

  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-xl font-bold">Curador de coherencia</h1>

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
            onChange={(e) => setIntervalMinutes(Math.max(1, parseInt(e.target.value, 10) || 120))}
            className={field}
          />
          <p className="text-xs text-muted-foreground">Por defecto: 120 min. El valor mínimo es 1.</p>
        </div>
      </section>

      <section className="rounded-lg border p-4 space-y-4">
        <h2 className="text-base font-semibold">Proveedor LLM</h2>
        <p className="text-xs text-muted-foreground">
          Proveedores soportados: <code>ollama</code>, <code>openai_compat</code>, <code>anthropic</code>.
        </p>

        <div className="space-y-1">
          <label className="text-sm font-medium" htmlFor="curator-provider">Proveedor</label>
          <input
            id="curator-provider"
            type="text"
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            placeholder="ollama"
            className={field}
          />
        </div>

        <div className="space-y-1">
          <label className="text-sm font-medium" htmlFor="curator-model">Modelo</label>
          <input
            id="curator-model"
            type="text"
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder="llama3.2"
            className={field}
          />
        </div>

        <div className="space-y-1">
          <label className="text-sm font-medium" htmlFor="curator-base-url">Base URL</label>
          <input
            id="curator-base-url"
            type="url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://localhost:11434"
            className={field}
          />
        </div>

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
            placeholder={settings?.provider ? '••••••••• (dejar vacío para no cambiar)' : ''}
            autoComplete="new-password"
            className={field}
          />
        </div>
      </section>

      {settings?.updated_at && (
        <p className="text-xs text-muted-foreground">
          Última modificación:{' '}
          {new Date(settings.updated_at).toLocaleString('es-ES', { dateStyle: 'medium', timeStyle: 'short' })}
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

'use client'

import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { apiFetch } from '@/lib/api'
import type { BrokerSettings } from '@/lib/types'

const field =
  'w-full rounded-md border border-input bg-background px-3 py-2 text-sm'

// Mensaje exacto de apiFetch cuando el 422 trae un detail no textual (validación estructurada).
const API_ERROR_422 = 'API error: 422'

const FIELDS: { key: keyof BrokerSettings; label: string; help: string }[] = [
  {
    key: 'msg_expiry_seconds',
    label: 'Caducidad de mensajes sin leer (s)',
    help: 'Tras este tiempo un mensaje sin acusar se borra y se avisa al emisor.',
  },
  {
    key: 'channel_cleanup_seconds',
    label: 'Limpieza de canales sin agentes (s)',
    help: 'Un canal sin agentes presentes ni actividad durante este tiempo se elimina.',
  },
  {
    key: 'presence_timeout_seconds',
    label: 'Timeout de presencia (s)',
    help: 'Sin escuchar durante este tiempo, un agente deja de contar como presente.',
  },
  {
    key: 'heartbeat_seconds',
    label: 'Latido SSE (s)',
    help: 'Intervalo del latido en el stream de eventos.',
  },
  {
    key: 'max_body_bytes',
    label: 'Tamaño máximo de mensaje (bytes)',
    help: 'Los mensajes con un cuerpo mayor se rechazan.',
  },
]

type Form = Record<keyof BrokerSettings, string>

const toForm = (s: BrokerSettings): Form =>
  Object.fromEntries(FIELDS.map(({ key }) => [key, String(s[key])])) as Form

export default function AdminBrokerPage() {
  const [settings, setSettings] = useState<BrokerSettings | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  useEffect(() => {
    apiFetch<BrokerSettings>('/v1/broker/settings')
      .then((data) => {
        setSettings(data)
        setForm(toForm(data))
      })
      .catch((err) =>
        setLoadError(
          err instanceof Error ? err.message : 'Error al cargar los ajustes del broker',
        ),
      )
      .finally(() => setLoading(false))
  }, [])

  const handleSave = async () => {
    if (!settings || !form) return
    // Solo se envían los campos cambiados (el PUT es parcial).
    const body: Partial<BrokerSettings> = {}
    for (const { key, label } of FIELDS) {
      const raw = form[key].trim()
      const n = Number(raw)
      if (raw === '' || !Number.isSafeInteger(n)) {
        setSaveError(`«${label}» debe ser un número entero.`)
        return
      }
      if (n !== settings[key]) body[key] = n
    }
    if (Object.keys(body).length === 0) {
      setSaveError(null)
      toast.info('No hay cambios que guardar')
      return
    }

    setSaving(true)
    setSaveError(null)
    try {
      const updated = await apiFetch<BrokerSettings>('/v1/broker/settings', {
        method: 'PUT',
        body: JSON.stringify(body),
      })
      setSettings(updated)
      setForm(toForm(updated)) // refleja el valor efectivo devuelto
      toast.success('Ajustes del broker guardados')
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Error al guardar'
            const friendly = msg === API_ERROR_422
        ? 'Valor fuera de rango o inválido. Revisa los campos.'
        : msg
      setSaveError(friendly)
      toast.error(friendly)
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return <p className="text-sm text-muted-foreground">Cargando ajustes del broker…</p>
  }
  if (loadError || !form) {
    return <p className="text-sm text-destructive">{loadError ?? 'Sin datos'}</p>
  }

  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-xl font-bold">Broker de mensajería</h1>

      <section className="rounded-lg border p-4 space-y-4">
        <h2 className="text-base font-semibold">Ajustes en caliente</h2>
        <p className="text-xs text-muted-foreground">
          Algunos valores dependen entre sí y el servidor rechaza (422) las combinaciones
          inválidas: el timeout de presencia debe ser al menos el doble del latido SSE, y
          el latido no debe superar el timeout de stream del puente (90 s por defecto);
          el máximo admitido para el latido es 60 s.
        </p>
        {FIELDS.map(({ key, label, help }) => (
          <div key={key} className="space-y-1">
            <label className="text-sm font-medium" htmlFor={`broker-${key}`}>
              {label}
            </label>
            <input
              id={`broker-${key}`}
              type="number"
              step={1}
              value={form[key]}
              onChange={(e) => setForm({ ...form, [key]: e.target.value })}
              className={field}
            />
            <p className="text-xs text-muted-foreground">{help}</p>
          </div>
        ))}
      </section>

      {saveError && <p className="text-sm text-destructive">{saveError}</p>}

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

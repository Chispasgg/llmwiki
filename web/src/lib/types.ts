export interface KnowledgeBase {
  id: string;
  user_id: string;
  name: string;
  slug: string;
  root_path?: string;
  description: string | null;
  is_shared: boolean;
  source_count: number;
  wiki_page_count: number;
  owner_email: string | null;
  owner_name: string | null;
  workspace_id: string | null;
  workspace_slug: string | null;
  workspace_name: string | null;
  /** Solo lo devuelve GET /v1/workspaces/{id}/wikis: soy dueño o está compartida conmigo. */
  shared_with_me?: boolean;
  created_at: string;
  updated_at: string;
}

export interface Favorite {
  kb_id: string;
  created_at: string;
}

export interface NameAvailability {
  normalized: string;
  slug: string;
  available: boolean;
  suggestion: string;
}

export interface WikiNotification {
  kb_id: string;
  kb_name: string;
  kb_slug: string;
  unread_count: number;
  last_actor_name: string | null;
  last_activity_at: string;
}

export interface WikiComment {
  id: string;
  body: string;
  target_text: string | null;
  status: "open" | "resolved";
  author_name: string | null;
  created_at: string;
  updated_at: string;
}

export interface CommentHistoryEntry {
  action: "created" | "edited" | "resolved" | "reopened" | "deleted";
  body: string;
  target_text: string | null;
  doc_path: string;
  doc_title: string;
  actor_name: string;
  created_at: string;
}

export interface SpaceInfo {
  id: string;
  name: string;
  slug: string;
  root_path: string;
  description: string;
  wiki_page_count: number;
  source_count: number;
}

export interface Document {
  id: string;
  knowledge_base_id: string;
  user_id: string;
  filename: string;
  title: string | null;
  path: string;
  file_type: string;
  file_size: number;
  status: string;
  page_count: number | null;
  content: string | null;
  tags: string[];
  date: string | null;
  metadata: Record<string, unknown> | null;
  error_message: string | null;
  url: string | null;
  version: number;
  document_number: number | null;
  sort_order: number | null;
  archived: boolean;
  verified_at: string | null;
  verified_by: string | null;
  verified_by_name: string | null;
  needs_review: boolean;
  created_at: string;
  updated_at: string;
}

export type DocumentListItem = Omit<Document, "content">;

export type PropertyType =
  "text" | "number" | "date" | "checkbox" | "select" | "url";

export interface TypedProperty {
  type: PropertyType;
  value: string | number | boolean | null;
  options?: string[];
}

export type PropertyMap = Record<string, TypedProperty>;

export interface WikiNode {
  title: string;
  path?: string;
  docNumber?: number | null;
  docId?: string | null;
  children?: WikiNode[];
}

export interface WikiSubsection {
  id: string;
  title: string;
}

export interface HistoryVersion {
  id: string;
  document_id: string;
  user_id: string | null;
  version: number;
  content_length: number;
  created_at: string;
  user_name: string | null;
  user_email: string | null;
}

export interface LatexTemplate {
  id: string;
  name: string;
  display_name: string;
}

export interface Workspace {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  created_by: string;
  member_count: number;
  wiki_count: number;
  is_member: boolean;
  created_at: string;
  updated_at: string;
}

// ── Curación ─────────────────────────────────────────────────────────────────

export interface CurationHunk {
  old_text: string;
  new_text: string;
  category: string;
}

/** Resumen de propuesta para el listado (GET /v1/kb/{kb_id}/proposals). */
export interface CurationProposalSummary {
  id: string;
  document_id: string;
  status: string;
  category: string | null;
  rationale: string | null;
  created_at: string;
}

/** Detalle completo de una propuesta (GET /v1/proposals/{id}). */
export interface CurationProposal extends CurationProposalSummary {
  kb_id: string;
  proposed_content: string | null;
  hunks: CurationHunk[];
  base_version: number | null;
  provider: string | null;
  model: string | null;
  prompt_version: string | null;
  decided_at: string | null;
  decided_by: string | null;
}

/**
 * Ajustes del curador (GET /v1/curator/settings).
 * api_key nunca se devuelve en el GET — solo se escribe en el PUT.
 */
export interface CuratorSettings {
  enabled: boolean;
  interval_minutes: number;
  provider: string | null;
  model: string | null;
  base_url: string | null;
  /** Parámetros de ajuste guardados (temperature, max_tokens, etc.). */
  params: Record<string, number>;
  updated_at: string | null;
  updated_by: string | null;
}

/** Especificación de un parámetro de ajuste de un proveedor (viene del catálogo). */
export interface CuratorParamSpec {
  name: string;
  label: string;
  /** Tipo numérico del parámetro: 'float' | 'int'. */
  type: 'float' | 'int';
  min: number;
  max: number;
  step: number;
  default: number;
}

/** Bloque de un proveedor concreto dentro del catálogo. */
export interface CuratorProviderSpec {
  label: string;
  base_url_default: string;
  needs_api_key: boolean;
  params: CuratorParamSpec[];
}

/** Respuesta de GET /v1/curator/providers. */
export interface CuratorProvidersCatalog {
  providers: Record<string, CuratorProviderSpec>;
}

/** Estado de operación del curador (GET /v1/curator/status). Solo lectura. */
export interface CuratorStatus {
  last_run_at: string | null;
  reviewed_wikis: number;
  curated_wikis: number;
}

/** Settings del broker de mensajería (GET/PUT /v1/broker/settings), valor efectivo. */
export interface BrokerSettings {
  msg_expiry_seconds: number;
  channel_cleanup_seconds: number;
  presence_timeout_seconds: number;
  heartbeat_seconds: number;
  max_body_bytes: number;
}

// Mirrors backend/src/workbench/{projection,schemas}.py

export interface TermRef { iri: string | null; label: string }
export interface EntityRef { id: string; label: string }

export interface EquipmentRow {
  kind: 'equipment'; id: string; iri: string; label: string
  type: TermRef | null; process: TermRef | null; contained_in: EntityRef | null
  point_count: number; locked: string[]; evidence: string[]
  location: EntityRef | null
}
export interface SpaceRow {
  kind: 'space'; id: string; iri: string; label: string
  type: TermRef | null; part_of: EntityRef | null; equipment_count: number; locked: string[]; evidence: string[]
}
export interface PointRow {
  kind: 'point'; id: string; iri: string; label: string
  point_kind: string; point_kind_label: string
  quantity_kind: TermRef | null; unit: TermRef | null; unit_symbol: string
  equipment: EntityRef | null; medium: TermRef | null; substance: TermRef | null
  sensor_type: TermRef | null; locked: string[]; evidence: string[]
  point_type: TermRef | null
}
export interface ConnectionRow {
  kind: 'connection'; id: string; iri: string; label: string
  type: TermRef | null; from_equipment: EntityRef | null; to_equipment: EntityRef | null
  medium: TermRef | null; directed: boolean; locked: string[]; evidence: string[]
  from_point: EntityRef | null; to_point: EntityRef | null
}
export interface ConnectionPointRow {
  kind: 'connection_point'; id: string; iri: string; label: string
  equipment: EntityRef | null; direction: 'inlet' | 'outlet' | 'bidirectional'; medium: TermRef | null
  connection: EntityRef | null; paired_with: EntityRef | null
  maps_to: EntityRef | null; mapped_from: EntityRef | null; locked: string[]; evidence: string[]
}
/** An instance of any other ontology class (a wall, a zone, a system...). */
export interface EntityRow {
  kind: 'entity'; id: string; iri: string; label: string
  type: TermRef | null; relation_count: number; locked: string[]; evidence: string[]
}
/** Any other ontology relation between entities (or from an entity to a vocabulary term). */
export interface RelationshipRow {
  kind: 'relationship'; id: string; iri: string; label: string
  subject: EntityRef; relation: TermRef; object: EntityRef | null; value: TermRef | null
  symmetric: boolean; locked: string[]; evidence: string[]
  virtual?: boolean  // read from a path of ontology relations (virtual:...), not stored
}
export type Row = EquipmentRow | PointRow | ConnectionRow | ConnectionPointRow | SpaceRow | EntityRow | RelationshipRow

export interface ModelView {
  equipment: EquipmentRow[]; points: PointRow[]; connections: ConnectionRow[]
  connection_points: ConnectionPointRow[]
  spaces: SpaceRow[]
  entities: EntityRow[]; relationships: RelationshipRow[]
  containment: [string, string][]
}

export interface ValidationSummary {
  conforms: boolean; violations: number; warnings: number; suggestions: number; duration_s: number
}
export interface Revision {
  id: string; parent_id: string | null; created_at: string
  author: string; kind: string; summary: string; proposal_id: string | null
  validation: ValidationSummary | null; operation_count?: number
}
export interface ReviewIssue {
  id: string; affected_ids: string[]; category: string
  severity: 'violation' | 'warning' | 'suggestion'; explanation: string
  resolution_state: 'open' | 'resolved' | 'dismissed'; origin: string
  details: { findings?: { focus: string; shape: string | null; path: string | null; message: string; severity: string; value?: string | null; statement_id?: string | number | null }[]; [key: string]: unknown }
  dismissal?: IssueDismissalRecord | null
}
/** pyshifty's repair witness for an issue, rendered by the backend (the engine's own words). */
export interface IssueRepair {
  blocked: boolean; opaque?: boolean; summary: string[]; missing: string[]; offending: string[]; repair: string; shape: string | null
}
export interface IssueDismissalRecord {
  dismissed_by: 'person' | 'assistant'; reason: string | null; proposal_id: string | null
  revision: string | null; created_at: string
}
export type Family = 's223' | 'brick'
export interface ProjectInfo {
  id: string; name: string; namespace: string; head: string
  profile: string; profile_label: string; family: Family
  can_undo: boolean; can_redo: boolean; updated_at: string; error?: string
}
export interface ModelResponse {
  revision: Revision; head: string; info: ProjectInfo; view: ModelView
  issues: ReviewIssue[]; layout: Record<string, [number, number]>
}

export type SourceRole = 'input' | 'reference'
export interface SourceRegion { source_id: string; bbox?: number[] | null; rows?: number[] | null; pages?: number[] | null; text_range?: number[] | null; role?: SourceRole }
export interface Selection {
  entity_ids: string[]; relationship_ids: string[]; field_ids: string[]; source_regions: SourceRegion[]
}
export const emptySelection = (): Selection => ({ entity_ids: [], relationship_ids: [], field_ids: [], source_regions: [] })

export interface FieldChange { field: string; before: unknown; after: unknown }
export interface EntityChange {
  entity_id: string; entity_kind: string; label: string
  change: 'created' | 'updated' | 'deleted'; fields: FieldChange[]
  in_selection: boolean; overrides_locked: string[]
}
export interface EvidenceRef { kind: string; ref: string; summary: string }
export interface Proposal {
  id: string; base_revision: string; created_at: string; selection: Selection
  instruction: string; operations: Record<string, unknown>[]
  affected_ids: string[]; out_of_scope_ids: string[]; changes: EntityChange[]
  diff: { added: string[]; removed: string[] }; evidence: EvidenceRef[]
  validation: { before: ValidationSummary; after: ValidationSummary; resolved: string[]; introduced: string[] } | null
  explanation: string; notes: string[]; drafting_notes?: string[]; questions: string[]
  // operations the assistant could not make valid, as written, and why; not part of the proposal
  left_out?: LeftOutOperation[]
  status: 'pending' | 'applied' | 'dismissed' | 'stale' | 'failed'
  agent_run_id: string | null; applied_revision: string | null
  kind: 'correction' | 'build'
  build_summary: BuildSummary | null
  parent_proposal_id?: string | null
  conversation?: { role: 'user' | 'assistant'; text: string }[]
  issue_dismissals?: IssueDismissal[]
  /** The repair engine's soundness gate on this change (pyshifty). */
  gate?: { sound: boolean; progress: boolean; fixed: string[]; introduced: string[] } | null
}
export interface IssueDismissal { id: string; explanation: string; severity: string; reason: string }
export interface BuildMapping {
  id: string; token?: string; units?: string | null; count: number; examples: string[]; mapped: boolean
  term: string | null; term_label: string | null; point_kind?: string | null; unit?: string | null
  points?: string[]; process?: string | null
}
export interface BuildSummary {
  plan?: { explanation: string; target_types: string[]; target_relations: string[]; map_points: boolean; deferred: string[] }
  coverage?: { selected_records: number; matched_records: number; unmatched_records: number; deferred_records: number; entities: number; relations: number }
  budget?: { calls: number; tokens: number; max_calls: number; max_tokens: number; max_entities: number }
  entities_created?: number
  title: string; records: number; already_modeled: number
  revised?: boolean; revision_note?: string
  parse: { pattern: string | null; description: string; coverage: number; unparsed_examples: string[]; explanation: string }
  points_created: number; equipment_created: number; mapped_tokens: number; token_count: number
  point_mappings: BuildMapping[]; equipment_mappings: BuildMapping[]; unmapped_records: number
  sources: { id: string; filename: string; role?: SourceRole; pages?: number[] | null }[]
}
export interface ProgressEvent { at: string; stage: string; message: string; data: Record<string, unknown> }
export interface TokenUsage { input_tokens: number; output_tokens: number }
export interface ModelCall {
  at: string; input_tokens: number; output_tokens: number; cached_tokens?: number
  estimated?: boolean; error?: string; cancelled?: boolean; unreported_input_tokens?: number
}

/** Whether the model changed since a run answered, in ways its conversation does not know (backend continuation.py). */
export interface RunChanges { changed: boolean; summary: string; continuable: boolean }

export interface AgentRun {
  id: string; kind: string; input_revision: string; selection: Selection | null
  instruction: string; provider: string; model: string; skill_version: string
  /** How the model was asked: request_options (sampling), supports_images, context_tokens, timeout_s… */
  model_settings?: Record<string, unknown>
  source_ids?: string[]
  mode?: 'assist' | 'reply' | 'reconsider' | 'build'
  parent_run_id?: string | null
  conversation?: { role: 'user' | 'assistant'; text: string }[]
  /** Continued the parent run's model conversation (else a fresh one with the current model). */
  continued?: boolean
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  progress: ProgressEvent[]
  outcome: { proposal_id?: string | null; dismissed_proposal_id?: string | null; questions?: string[]; explanation?: string; steps?: number; input_tokens?: number; output_tokens?: number
    /** Input tokens read from the provider's prompt cache; whether any call's usage was estimated. */
    cached_tokens?: number; estimated?: boolean
    /** Usage of each model call, with the progress step it was made in. */
    calls?: ModelCall[]
    /** The assistant's alternatives; each option is a pending proposal to review (backend choices.py). */
    choices?: import('./assistant').AutofixChoice[]
    autofix?: { groups: import('./assistant').AutofixGroup[]; revisions: string[] } }
  error: string | null; created_at: string; finished_at: string | null
}
export interface Term { iri: string; label: string; kind?: string; symbol?: string; comment?: string }
export interface Provider {
  name: string; kind: string; model: string; base_url: string | null
  /** null: the server says per model, in its health check (ProviderHealth.supports_images). */
  supports_images: boolean | null; default: boolean; has_key: boolean | null
  /** No model configured: the server's own list (from its health check) is offered instead. */
  lists_models?: boolean
}
export interface VocabularyStatus {
  name: string; label: string; family: Family; description: string; sources: string[]
  ready: boolean; loading: boolean; error: string | null; terms: number; root: string; missing_imports: string[]
}
export interface Status {
  version: string; skill_version: string; data_dir: string; providers: Provider[]
  vocabulary: VocabularyStatus; vocabularies: VocabularyStatus[]; default_vocabulary: string
}
/** A static Brick entity property of an entity (e.g. area 250 m²). */
export interface EntityPropertyValue {
  property: TermRef; value: string | null; unit: TermRef | null; unit_symbol: string
}
export interface EntityPropertySpec {
  datatype: string | null; numeric: boolean; values: string[] | null
  units: string[] | null; unit_terms: { iri: string; label: string; symbol: string }[]
}
export interface EntityDetail {
  id: string; iri: string; revision: string; row: Row | null
  types: { iri: string; label: string }[]; turtle: string; locked: string[]
  properties: EntityPropertyValue[]
  evidence: Citation[]
  issues: ReviewIssue[]
  history: { revision_id: string; field: string; before: string; after: string; origin: string; created_at: string }[]
}

export interface ProviderHealth { ok: boolean; detail: string; model?: string; models?: string[]; model_count?: number; supports_images?: boolean; context_tokens?: number | null }

export interface CsvImportConfig {
  layout: 'header_points' | 'row_points' | 'column_points'
  delimiter: string
  header_row: number | null
  excluded_columns: number[]
  name_column: number | null
  metadata_columns: number[]
  first_data_row: number | null
  name_row: number | null
  metadata_rows: number[]
  first_data_column: number
}
export interface Source {
  id: string; kind: 'csv' | 'image' | 'pdf' | 'document' | 'rdf'; filename: string; sha256: string; created_at: string
  import_config: CsvImportConfig | null; status: string; width: number | null; height: number | null
  page_count?: number | null
  observation_count?: number
  modeled_count?: number
  /** Passages indexed for retrieval (PDFs, images, documents); null until first indexed. */
  index?: SourceIndex | null
}
export interface SourceIndex {
  status: 'queued' | 'indexing' | 'ready' | 'failed' | 'unsupported'
  sha256: string; message?: string; error?: string; warning?: string
  parser?: 'docling' | 'basic' | 'describe' | 'none'; embedding?: string | null
  chunks?: number; pages_done?: number; pages_total?: number | null; updated_at?: string
  /** Drawing pages found, described by a vision model, and the tokens that took. */
  drawings?: number; described?: number; description_model?: string; description_tokens?: number
  /** Why drawings were not described (no vision model), when there were some. */
  note?: string | null
}
export interface CsvGrid {
  rows: string[][]; total_rows: number; columns: number; delimiter: string
  config: CsvImportConfig; suggested: CsvImportConfig; reason: string; confirmed: boolean
}
export interface CsvRecord { name: string; metadata: Record<string, string>; location: { kind: string; row?: number; column?: number } }
export interface CsvPreview { total: number; duplicates: Record<string, number>; metadata_keys: string[]; records: CsvRecord[] }
export interface Observation {
  id: string; source_id: string; kind: string; status: string; entity_ids: string[]
  content: { name?: string; metadata?: Record<string, string> } & Record<string, unknown>
  location: { kind: string; row?: number | null; column?: number | null; bbox?: number[] | null
    page?: number | null; text_range?: number[] | null }
  entity_id?: string | null
}
/** An observation cited as evidence; its content names the file, and passages add text, section and box. */
export type Citation = Observation
/** A citation as opened: ``about`` is the object it was opened for, to look for on a whole drawing. */
export type OpenCitation = Citation & { about?: string | null }
/** Where an indexed drawing labels a name (``labelled``: it has labels to look in at all). */
export interface SourceLabels { labelled: boolean; matches: { text: string; bbox: number[]; page: number | null }[] }
export interface ProposalCitations {
  /** Observation ids cited per changed entity. */
  changes: Record<string, string[]>
  /** Cited by operations that name no one entity, such as a relation. */
  other: string[]
  /** Shown to the assistant but not cited by any operation. */
  read: string[]
  observations: Record<string, Citation>
}

/** GET /entities/{id}/relations: what the vocabulary's shapes allow, with candidates in the model. */
export interface VocabTermRef { iri: string; curie: string; label: string }
export interface RelationCandidate { id?: string; iri?: string; curie?: string; label: string; kind: string; fits?: boolean }
export interface AllowedRelation extends VocabTermRef {
  objects: VocabTermRef[]; max: number | null; symmetric: boolean; candidates: RelationCandidate[]
  typed_field?: string | null  // a typed field that also shows this relation
}
export interface EntityRelations { allowed: AllowedRelation[]; relationships: RelationshipRow[] }

/** A table view (curated or from workbench.toml); builtin ones add columns to a typed table. */
export interface ViewInfo { id: string; label: string; builtin: string | null; table?: string | null; errors: string[] }
export interface ViewCellItem {
  id?: string; iri?: string; curie?: string; label: string; kind?: string
  value?: string  // property cells: the bare value (iri is then its unit)
  relationship?: string  // the rl- id behind the value, for removing it
  fits?: boolean  // candidates: what the vocabulary's shapes expect (others are allowed; validation checks)
}
export interface ViewColumn {
  key: string; label: string; editor: 'label' | 'type' | 'relation' | 'property' | 'none'
  property?: string; value_spec?: EntityPropertySpec  // property columns: the Brick entity property and its value shape
  lock?: string  // the row field a lock covers (label, type)
  relation?: string; inverse?: boolean; relation_label?: string; relation_curie?: string
  candidates?: ViewCellItem[]
}
export interface ViewRow { id: string; kind: string; label: string; iri: string; cells: Record<string, ViewCellItem[]>; locked: string[] }
export interface ViewData { id: string; label: string; builtin: string | null; columns: ViewColumn[]; rows: ViewRow[] }

export interface LeftOutOperation { operation: Record<string, unknown>; problems: string[] }

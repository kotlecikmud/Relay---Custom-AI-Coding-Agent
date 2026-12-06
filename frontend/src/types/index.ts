export interface Project {
  id: string;
  name: string;
  description?: string;
  project_type: 'local' | 'remote';
  path: string;
  remote_url?: string;
  default_branch: string;
  detected_frameworks: string[];
  detected_languages: string[];
  created_at: string;
  updated_at: string;
}

export type ProcessingMode = 'standard' | 'advanced' | '3d_modeling';
export type Engine3D = 'auto' | 'blender' | 'solidcraft';

/** One check of the 3D environment (binary found, add-on port answering ...) */
export interface Cad3DCheck { id: string; engine: 'blender' | 'solidcraft'; label: string; ok: boolean; optional?: boolean; detail: string }

/** GET /api/3d/status: saved settings, cheap environment checks and the bridges running right now (kept in the store as `bridge3d`). */
export interface Bridge3DStatus {
  config: Record<string, any>;
  ready: boolean;
  engines: { blender: boolean; solidcraft: boolean };
  blender_live: boolean;
  blender_effective_mode?: 'headless' | 'live';
  checks: Cad3DCheck[];
  running: Record<string, { solidcraft?: { running: boolean; version?: string | null }; blender?: { running: boolean; mode?: string | null; blender?: string | null } }>;
}

/** What a create_* / modify_* / inspect 3D tool reported, shown as a preview card in the chat. */
export interface Model3DResult {
  id: string;
  tool: string;
  engine: 'blender' | 'solidcraft';
  path: string;                 // project file, e.g. models/bracket.sc
  previewPath: string;          // .relay3d/previews/....png (served by GET /api/3d/preview)
  status: 'ok' | 'needs_attention';
  issues: string[];
  bodies?: number | null;       // SolidCraft bodies / Blender geometry objects
  volumeMm3?: number | null;
  bboxMm?: number[] | null;     // [x, y, z] size in millimetres
  triangles?: number | null;
  parameters: string[];         // SolidCraft parameter names
  exports: string[];
  at: number;
}

export interface Session {
  id: string;
  project_id: string;
  title: string;
  provider: string;
  model: string;
  approval_mode: 'Supervised' | 'Autonomous' | 'Custom';
  /** 'standard' | 'advanced' (dropped documents -> reviewed plan -> project framework / source + binary analysis) | '3d_modeling' (Blender / SolidCraft tools) */
  mode?: ProcessingMode;
  /** 3D modeling mode only: which CAD back-end the agent prefers */
  active_3d_engine?: Engine3D;
  /** true = no step limit at all */
  unlimited_steps?: boolean;
  /** custom number of steps; null/absent = the default from Settings, else 60 (auto-extended to 120 while progressing) */
  step_limit?: number | null;
  re_state?: { pending_plan?: PlanReview; plan?: Array<{ n: number; title: string; details: string; status: string; note: string }> } | null;
  created_at: string;
}

export interface PlanStep {
  step_number: number;
  title: string;
  details: string;
  status?: 'pending' | 'in_progress' | 'completed' | 'skipped' | 'failed';
  note?: string;
}

/** An Advanced-mode plan: first proposed for review, then tracked while the agent works through it. */
export interface PlanReview {
  task_id?: string;
  steps: PlanStep[];
  requires_approval: boolean;
  revision: number;
  docs: string[];
  binaries: string[];
  digest_preview: string;
  /** true while waiting for the user's decision */
  reviewing?: boolean;
}

export interface ToolCall {
  id: string;
  name: string;
  arguments: Record<string, any>;
}

export interface ImageAttachment {
  mime: string;   // image/png | image/jpeg | image/webp | image/gif
  data: string;   // base64, without the data: prefix
  name?: string;
}

/** A TXT / MD / PDF dropped onto the chat. `data` is only set while it is being sent; stored messages carry name and size. */
export interface DocumentAttachment {
  name: string;
  mime?: string;
  data?: string;      // base64
  kind?: 'txt' | 'md' | 'pdf';
  chars?: number;
  pages?: number;
}

export interface Message {
  id: string;
  session_id: string;
  role: 'user' | 'assistant' | 'system' | 'tool' | 'notice'; // 'notice' = local-only status line (e.g. key handoff)
  content: string;
  tool_call_id?: string;
  tool_calls?: ToolCall[];
  images?: ImageAttachment[] | null;
  documents?: DocumentAttachment[] | null;
  created_at: string;
}

export interface TaskStep {
  id: string;
  step_number: number;
  description: string;
  status: 'pending' | 'in_progress' | 'completed' | 'failed' | 'skipped';
}

export interface Task {
  id: string;
  session_id: string;
  prompt: string;
  status: 'Created' | 'Planning' | 'Awaiting approval' | 'Awaiting plan approval' | 'Running' | 'Paused' | 'Switching provider' | 'Validating' | 'Completed' | 'Failed' | 'Cancelled';
  provider: string;
  model: string;
  iteration: number;
  max_iterations: number;
  plan_summary?: string;
  result_summary?: string;
  error_message?: string;
}

export interface FileItem {
  name: string;
  path: string;
  type: 'file' | 'directory';
  size?: number;
  children?: FileItem[];
}

export interface GitStatus {
  is_git: boolean;
  branch?: string;
  branches?: string[];
  is_dirty?: boolean;
  untracked?: string[];
  modified?: string[];
  staged?: string[];
  untracked_truncated?: boolean;
  hidden_untracked?: string[];
}

export interface UsageRecord {
  id: string;
  provider: string;
  model: string;
  is_simulated: boolean;
  is_estimated: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd: number;
}

export interface ProviderSetting {
  provider_name: string;
  has_key: boolean;
  base_url?: string;
  default_model?: string;
  enabled: boolean;
}

/** Live one-line status shown at the bottom of the chat while the agent works. */
export interface LiveStatus {
  phase: 'scanning' | 'thinking' | 'tool' | 'switching' | 'waiting' | string;
  text: string;
}

export type ViewMode = 'editor' | 'diff' | 'modified_parts';
export type CompareBase = 'ai' | 'git';

/** A file open in the centre workspace. Each tab has its own view mode (editor / diff). */
export interface OpenFile {
  path: string;
  content: string;          // what the editor / diff currently shows on the "modified" side
  savedContent: string;     // what is on disk (used for the unsaved-changes dot)
  baseContent?: string;     // diff baseline: the file as it was before the AI edited it (or when it was opened)
  gitBase?: string | null;  // diff baseline: the file at Git HEAD ('' = new file, null = not a Git repository)
  gitLoaded?: boolean;
  compare?: CompareBase;    // which baseline the diff uses
  isDirty?: boolean;
  mode: ViewMode;
  agentEdited?: boolean;
  created?: boolean;
  deleted?: boolean;
}

/** Sent by the backend (SSE `file_changed`) every time the agent writes, edits or deletes a file. */
export interface FileChange {
  path: string;
  before: string;
  after: string;
  created: boolean;
  deleted: boolean;
}

export interface GitFileVersions {
  path: string;
  is_git: boolean;
  status: 'modified' | 'untracked' | 'deleted' | 'unchanged';
  original: string;
  current: string;
  in_head: boolean;
  exists: boolean;
  binary: boolean;
  too_large: boolean;
}

/** An edit the agent is typing right now (SSE `tool_stream`), shown in the chat before any file is written. */
export interface LiveEdit {
  key: string;                 // `${stream_id}:${index}`
  streamId: string;
  index: number;
  callId?: string;
  name: 'edit_file' | 'write_file';
  filepath: string;
  searchBlock?: string;        // edit_file: the text being replaced
  replaceBlock?: string;       // edit_file: the new text
  content?: string;            // write_file: the new file content
  streaming: boolean;          // still being generated by the model
  state: 'streaming' | 'ready' | 'applied' | 'failed';
  note?: string;               // failure reason, or how the match was made
}

export interface RateWindow {
  limit: number | null;
  remaining: number | null;
  reset?: string | null;
}

/** One API key of the fallback queue, with its own usage numbers. */
export interface ProviderAccountInfo {
  id: string;
  provider_name: string;
  label: string;
  has_key: boolean;
  base_url?: string | null;
  default_model?: string | null;
  priority_order: number;
  enabled: boolean;
  status: string;
  rate_limit_reason?: string | null;
  reset_at?: string | null;
  tokens_used: number;
  prompt_tokens: number;
  completion_tokens: number;
  requests: number;
  tokens_24h: number;
  last_used_at?: string | null;
  models_used: { model: string; tokens: number; requests: number }[];
  limits?: { requests?: RateWindow; tokens?: RateWindow; captured_at?: string; windows?: Record<string, string> } | null;
  request_token_limit?: number | null;
  quota_used_percent: number | null; // null = the provider has not told us a limit yet (never a made-up number)
  quota_basis?: string | null;
  rate_limit_delay_seconds?: number;      // the delay between two calls on this key (typed by hand, or probed/learned)
  rate_limit_delay_manual?: boolean;      // stored form of learn mode: true = learn OFF (the delay is fixed)
  rate_limit_learn?: boolean;             // learn mode: ON = the delay is probed (-0.1 s per 10 good calls); a rate limit adds 0.5 s and turns it OFF
  rate_limit_delay_current?: number;      // what is actually waited between calls right now
}

export interface AccountModel {
  id: string;
  kind: 'chat' | 'other';
  status: string;
  note: string;
  context_window?: number | null;
  max_output?: number | null;
  owned_by?: string | null;
  tokens_used: number;
  requests: number;
}

export interface AccountModelsResponse {
  account_id: string;
  provider_name: string;
  current_model?: string | null;
  cached: boolean;
  fetched_at: string;
  models: AccountModel[];
}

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

export interface Session {
  id: string;
  project_id: string;
  title: string;
  provider: string;
  model: string;
  approval_mode: 'Supervised' | 'Autonomous' | 'Custom';
  created_at: string;
}

export interface ToolCall {
  id: string;
  name: string;
  arguments: Record<string, any>;
}

export interface Message {
  id: string;
  session_id: string;
  role: 'user' | 'assistant' | 'system' | 'tool' | 'notice'; // 'notice' = local-only status line (e.g. key handoff)
  content: string;
  tool_call_id?: string;
  tool_calls?: ToolCall[];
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
  status: 'Created' | 'Planning' | 'Awaiting approval' | 'Running' | 'Paused' | 'Switching provider' | 'Validating' | 'Completed' | 'Failed' | 'Cancelled';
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

export interface ChangeItem { type: 'added' | 'changed' | 'fixed' | 'removed' | 'security'; en: string; pl?: string }
export interface ChangelogEntry {
  version: string;
  date?: string;
  title?: { en: string; pl?: string };
  changes: ChangeItem[];
}
export interface UpdateError { code: string; message?: string; [k: string]: unknown }
export interface CheckResult {
  checked_at: string;
  ok: boolean;
  current: string;
  latest?: string;
  sha?: string;
  released_at?: string;
  signature_verified?: boolean;
  update_available: boolean;
  notes?: ChangelogEntry[];
  error?: UpdateError;
}
export interface PendingUpdate { sha: string; version: string; from_version: string }
export interface UpdateResult {
  status: 'success' | 'rolled_back' | 'failed';
  from_version: string;
  to_version?: string;
  error?: UpdateError;
  finished_at: string;
}
export interface UpdateStatus {
  current_version: string;
  channel: string;
  repo: string;
  branch: string;
  enabled: boolean;
  mode?: 'git' | 'archive' | 'none';   // git = cloned install, archive = git-free install from a release ZIP
  disabled_reason: string | null;
  supervised: boolean;
  auto_check: boolean;
  check_interval_hours: number;
  pending: PendingUpdate | null;
  last_check: CheckResult | null;
  last_result: UpdateResult | null;
}
export interface WhatsNew {
  show: boolean;
  from_version: string | null;
  to_version: string;
  first_run: boolean;
  entries: ChangelogEntry[];
  result: UpdateResult | null;
}

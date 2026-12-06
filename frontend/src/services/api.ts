import type { DocumentAttachment, ImageAttachment } from '../types';
import type { UpdateStatus, CheckResult, WhatsNew } from '../types/updates';

const API_BASE = '/api';

// Parse a JSON response, throwing a readable error for HTTP failures (4xx/5xx).
async function parseOrThrow(res: Response) {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body?.detail === 'string' ? body.detail : JSON.stringify(body?.detail ?? body);
    } catch {
      /* response had no JSON body */
    }
    throw new Error(`${res.status} ${detail}`);
  }
  return res.json();
}

/** fetch that gives up after `ms` (so a stuck request can never leave a spinner running forever). */
async function fetchWithTimeout(url: string, ms: number, init: RequestInit = {}): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), ms);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } catch (err: any) {
    if (err?.name === 'AbortError') throw new Error(`The server did not answer within ${Math.round(ms / 1000)}s.`);
    throw err;
  } finally {
    window.clearTimeout(timer);
  }
}

/**
 * Error of the update API. The backend answers with `detail: { code, message, ...extra }` (a stable `code` the UI translates);
 * everything besides code and message lands in `info` (for example `count` for "tasks_running", `files` for "local_changes").
 */
export class UpdateApiError extends Error {
  code: string;
  info: Record<string, unknown>;
  status: number;
  constructor(code: string, message: string, info: Record<string, unknown> = {}, status = 0) {
    super(message || code);
    this.name = 'UpdateApiError';
    this.code = code;
    this.info = info;
    this.status = status;
  }
}

async function updateRequest<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, init);
  } catch {
    throw new UpdateApiError('offline', 'The server did not answer.');
  }
  if (!res.ok) {
    let detail: any = null;
    try { detail = (await res.json())?.detail; } catch { /* no JSON body */ }
    if (detail && typeof detail === 'object') {
      const { code, message, ...info } = detail as Record<string, unknown>;
      throw new UpdateApiError(String(code || 'generic'), String(message || res.statusText), info, res.status);
    }
    throw new UpdateApiError('generic', typeof detail === 'string' ? detail : res.statusText, {}, res.status);
  }
  return res.json() as Promise<T>;
}

const jsonInit = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
});

/** Every part of a bundle can be chosen on its own. */
export const BUNDLE_SECTIONS = ['settings', 'ghidra_config', 'rea_config', 'local_ai_setup', 'api_keys', 'projects', 'chats', 'sessions', 'ghidra_cache'] as const;
export type BundleSection = (typeof BUNDLE_SECTIONS)[number];

export interface BundleExportOptions {
  passphrase?: string;
  sections: BundleSection[];
  project_ids?: string[] | null;
  include_files: boolean;
  include_git: boolean;
}

export const api = {
  // Projects
  async getProjects() {
    const res = await fetch(`${API_BASE}/projects`);
    return res.json();
  },
  async getProject(id: string) {
    const res = await fetch(`${API_BASE}/projects/${id}`);
    return res.json();
  },
  async createProject(data: any) {
    const res = await fetch(`${API_BASE}/projects`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return res.json();
  },
  async deleteProject(id: string, deleteFiles: boolean = false) {
    const res = await fetch(`${API_BASE}/projects/${id}?delete_files=${deleteFiles}`, {
      method: 'DELETE',
    });
    return parseOrThrow(res);
  },
  async getStepLimitSetting(): Promise<{ default_step_limit: number | null; built_in: number; max: number }> {
    return parseOrThrow(await fetch(`${API_BASE}/settings/step-limit`));
  },
  async putStepLimitSetting(default_step_limit: number | null) {
    const res = await fetch(`${API_BASE}/settings/step-limit`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ default_step_limit }),
    });
    return parseOrThrow(res);
  },
  async updateProject(id: string, data: { name?: string; description?: string; path?: string; create_if_missing?: boolean }) {
    const res = await fetch(`${API_BASE}/projects/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async exportProject(id: string) {
    const res = await fetch(`${API_BASE}/projects/${id}/export`);
    return parseOrThrow(res);
  },
  async importProject(data: { export_data: any; path: string; name?: string }) {
    const res = await fetch(`${API_BASE}/projects/import`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },

  // Sessions
  async getSessions(projectId: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/sessions`);
    return res.json();
  },
  async createSession(projectId: string, data: any) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/sessions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async deleteSession(sessionId: string) {
    const res = await fetch(`${API_BASE}/sessions/${sessionId}`, {
      method: 'DELETE',
    });
    return parseOrThrow(res);
  },
  async getSession(id: string) {
    const res = await fetch(`${API_BASE}/sessions/${id}`);
    return res.json();
  },
  async updateSession(id: string, data: any) {
    const res = await fetch(`${API_BASE}/sessions/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return res.json();
  },

  // Messages & Tasks
  async sendMessage(sessionId: string, content: string, images: ImageAttachment[] = [], documents: DocumentAttachment[] = []) {
    const res = await fetch(`${API_BASE}/sessions/${sessionId}/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, images, documents: documents.map((d) => ({ name: d.name, mime: d.mime, data: d.data })) }),
    });
    return parseOrThrow(res);
  },
  async submitApproval(taskId: string, decision: 'approved' | 'rejected' | 'cancelled') {
    const res = await fetch(`${API_BASE}/tasks/${taskId}/approval`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision }),
    });
    return res.json();
  },
  async submitPlanDecision(taskId: string, body: { decision: 'approved' | 'revise' | 'cancelled'; comments?: string; steps?: string[] }) {
    const res = await fetch(`${API_BASE}/tasks/${taskId}/plan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return parseOrThrow(res);
  },

  // Ghidra integration
  async getGhidraConfig() {
    return parseOrThrow(await fetch(`${API_BASE}/ghidra/config`));
  },
  async saveGhidraConfig(data: Record<string, any>) {
    const res = await fetch(`${API_BASE}/ghidra/config`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async getGhidraDiagnostics() {
    return parseOrThrow(await fetch(`${API_BASE}/ghidra/diagnostics`));
  },
  async testGhidra() {
    return parseOrThrow(await fetch(`${API_BASE}/ghidra/test`, { method: 'POST' }));
  },
  // REA (Reverse Engineer Anything) integration
  // 3D modeling (Blender / SolidCraft)
  async get3dStatus() {
    return parseOrThrow(await fetch(`${API_BASE}/3d/status`));
  },
  async save3dConfig(data: Record<string, any>) {
    const res = await fetch(`${API_BASE}/3d/configure`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async test3dEngine(engine: 'blender' | 'solidcraft') {
    // starts the real program (a headless Blender job can take a while)
    return parseOrThrow(await fetchWithTimeout(`${API_BASE}/3d/test?engine=${engine}`, 180_000, { method: 'POST' }));
  },
  async get3dModels() {
    return parseOrThrow(await fetch(`${API_BASE}/3d/models`));
  },
  preview3dUrl(projectId: string, path: string) {
    return `${API_BASE}/3d/preview?project_id=${encodeURIComponent(projectId)}&path=${encodeURIComponent(path)}`;
  },
  /** Downloads a model into Ollama and reports Ollama's progress lines ({status, total, completed} or {error}). */
  async pullOllamaModel(model: string, onProgress: (p: { status?: string; total?: number; completed?: number; error?: string }) => void, baseUrl?: string) {
    const res = await fetch(`${API_BASE}/local-ai/pull`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model, base_url: baseUrl || undefined }),
    });
    if (!res.ok || !res.body) throw new Error(`${res.status} ${res.statusText}`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        try { onProgress(JSON.parse(line)); } catch { /* ignore a partial line */ }
      }
    }
  },

  async getReaConfig() {
    return parseOrThrow(await fetch(`${API_BASE}/rea/config`));
  },
  async saveReaConfig(data: Record<string, any>) {
    const res = await fetch(`${API_BASE}/rea/config`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async getReaDiagnostics() {
    return parseOrThrow(await fetch(`${API_BASE}/rea/diagnostics`));
  },
  async testRea() {
    return parseOrThrow(await fetch(`${API_BASE}/rea/test`, { method: 'POST' }));
  },
  async pauseTask(taskId: string) {
    return fetch(`${API_BASE}/tasks/${taskId}/pause`, { method: 'POST' });
  },
  async resumeTask(taskId: string) {
    return fetch(`${API_BASE}/tasks/${taskId}/resume`, { method: 'POST' });
  },
  async cancelTask(taskId: string) {
    return fetch(`${API_BASE}/tasks/${taskId}/cancel`, { method: 'POST' });
  },

  // Files
  async getFiles(projectId: string, subpath: string = '.', force: boolean = false) {
    const res = await fetchWithTimeout(
      `${API_BASE}/projects/${projectId}/files?subpath=${encodeURIComponent(subpath)}${force ? '&force=true' : ''}`,
      30000,
      { cache: 'no-store' },
    );
    return parseOrThrow(res);
  },
  async getFile(projectId: string, filepath: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/file?filepath=${encodeURIComponent(filepath)}`);
    return res.json();
  },
  async saveFile(projectId: string, filepath: string, content: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/file`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filepath, content }),
    });
    return res.json();
  },

  // Git
  async getGitStatus(projectId: string, force: boolean = false) {
    const res = await fetchWithTimeout(`${API_BASE}/projects/${projectId}/git/status${force ? '?force=true' : ''}`, 30000, { cache: 'no-store' });
    return parseOrThrow(res);
  },
  async getGitDiff(projectId: string, cached: boolean = false) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/diff?cached=${cached}`);
    return res.json();
  },
  async getGitFile(projectId: string, filepath: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/file?filepath=${encodeURIComponent(filepath)}`);
    return parseOrThrow(res);
  },
  async getGitLog(projectId: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/log`);
    return res.json();
  },
  async gitCommit(projectId: string, message: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/commit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message }),
    });
    return res.json();
  },
  async gitBranch(projectId: string, branch: string, createNew: boolean = false) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/branch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ branch, create_new: createNew }),
    });
    return res.json();
  },
  async gitPush(projectId: string, branch?: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/push`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ branch }),
    });
    return res.json();
  },

  // Settings
  async getProviderSettings() {
    const res = await fetch(`${API_BASE}/settings/providers`);
    return parseOrThrow(res);
  },
  async updateProviderSetting(data: any) {
    const res = await fetch(`${API_BASE}/settings/providers`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },

  // Workspaces Directory & Migration
  async getWorkspacesDir() {
    const res = await fetch(`${API_BASE}/settings/workspaces-dir`);
    return parseOrThrow(res);
  },
  async updateWorkspacesDir(new_path: string, migrate_files: boolean = false) {
    const res = await fetch(`${API_BASE}/settings/workspaces-dir`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ new_path, migrate_files }),
    });
    return parseOrThrow(res);
  },
  async getMigrationStatus() {
    const res = await fetch(`${API_BASE}/settings/workspaces-dir/migration`);
    return parseOrThrow(res);
  },
  async cancelMigration() {
    const res = await fetch(`${API_BASE}/settings/workspaces-dir/cancel-migration`, {
      method: 'POST',
    });
    return parseOrThrow(res);
  },

  // Agent system prompt & rules
  async getAgentPrompt() {
    const res = await fetch(`${API_BASE}/settings/agent-prompt`);
    return parseOrThrow(res);
  },
  async updateAgentPrompt(sections: { system_prompt?: string; rules?: string; guidance?: string }) {
    const res = await fetch(`${API_BASE}/settings/agent-prompt`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(sections),
    });
    return parseOrThrow(res);
  },
  async resetAgentPrompt(sectionNames?: string[]) {
    const res = await fetch(`${API_BASE}/settings/agent-prompt/reset`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sections: sectionNames ?? null }),
    });
    return parseOrThrow(res);
  },

  // Available Providers
  async getAvailableProviders() {
    const res = await fetch(`${API_BASE}/providers/available`);
    return parseOrThrow(res);
  },

  // Fallback Queue
  async getFallbackQueue() {
    const res = await fetch(`${API_BASE}/settings/fallback-queue`);
    return parseOrThrow(res);
  },
  async createFallbackAccount(data: any) {
    const res = await fetch(`${API_BASE}/settings/fallback-queue/accounts`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async updateFallbackAccount(id: string, data: any) {
    const res = await fetch(`${API_BASE}/settings/fallback-queue/accounts/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async getAccountModels(accountId: string, refresh: boolean = false) {
    const res = await fetch(`${API_BASE}/settings/fallback-queue/accounts/${accountId}/models?refresh=${refresh}`);
    return parseOrThrow(res);
  },
  async getGeminiKnownModels() {
    const res = await fetch(`${API_BASE}/providers/gemini/models`);
    return parseOrThrow(res);
  },
  async discoverGeminiModels(data: { api_key?: string; account_id?: string }) {
    const res = await fetch(`${API_BASE}/providers/gemini/discover`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async getGroqKnownModels() {
    const res = await fetch(`${API_BASE}/providers/groq/models`);
    return parseOrThrow(res);
  },
  async discoverGroqModels(data: { api_key?: string; account_id?: string }) {
    const res = await fetch(`${API_BASE}/providers/groq/discover`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  async testFallbackAccount(id: string) {
    const res = await fetch(`${API_BASE}/settings/fallback-queue/accounts/${id}/test`, {
      method: 'POST',
    });
    return parseOrThrow(res);
  },
  async deleteFallbackAccount(id: string) {
    const res = await fetch(`${API_BASE}/settings/fallback-queue/accounts/${id}`, {
      method: 'DELETE',
    });
    return parseOrThrow(res);
  },
  async reorderFallbackQueue(account_ids: string[]) {
    const res = await fetch(`${API_BASE}/settings/fallback-queue/reorder`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account_ids }),
    });
    return parseOrThrow(res);
  },

  // Workstation bundle: settings + API keys + projects in one zip
  async exportBundle(opts: BundleExportOptions): Promise<{ blob: Blob; filename: string }> {
    const res = await fetch(`${API_BASE}/settings/bundle/export`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(opts),
    });
    if (!res.ok) await parseOrThrow(res); // throws with the server's message
    const disposition = res.headers.get('Content-Disposition') || '';
    const match = /filename="?([^";]+)"?/i.exec(disposition);
    return { blob: await res.blob(), filename: match?.[1] || 'relay-bundle.zip' };
  },
  async inspectBundle(file: File, passphrase: string = '') {
    const form = new FormData();
    form.append('file', file);
    form.append('passphrase', passphrase);
    return parseOrThrow(await fetch(`${API_BASE}/settings/bundle/inspect`, { method: 'POST', body: form }));
  },
  async getBundleOverview() {
    return parseOrThrow(await fetch(`${API_BASE}/settings/bundle/overview`));
  },
  async getLocalAIConfig() {
    return parseOrThrow(await fetch(`${API_BASE}/local-ai/config`));
  },
  async saveLocalAIConfig(data: { provider?: string; ollama_url?: string; lmstudio_url?: string; model?: string }) {
    return parseOrThrow(await fetch(`${API_BASE}/local-ai/config`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }));
  },
  async importBundle(file: File, opts: {
    passphrase: string; sections: BundleSection[];
    apply_machine_paths: boolean; project_indexes: number[] | null; project_paths: Record<number, string>;
  }) {
    const form = new FormData();
    form.append('file', file);
    form.append('passphrase', opts.passphrase);
    form.append('sections', opts.sections.join(','));
    form.append('apply_machine_paths', String(opts.apply_machine_paths));
    form.append('project_indexes', opts.project_indexes ? opts.project_indexes.join(',') : '');
    form.append('project_paths', JSON.stringify(opts.project_paths));
    return parseOrThrow(await fetch(`${API_BASE}/settings/bundle/import`, { method: 'POST', body: form }));
  },

  async getLocalAIDiagnostics(provider: 'ollama' | 'lmstudio', baseUrl?: string) {
    const query = new URLSearchParams({ provider });
    if (baseUrl) query.set('base_url', baseUrl);
    const res = await fetch(`${API_BASE}/local-ai/diagnostics?${query.toString()}`);
    return parseOrThrow(res);
  },
  async testLocalAI(data: { provider: 'ollama' | 'lmstudio'; model: string; base_url?: string }) {
    const res = await fetch(`${API_BASE}/local-ai/test`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    });
    return parseOrThrow(res);
  },
  // Checkpoints
  async getTaskCheckpoints(taskId: string) {
    const res = await fetch(`${API_BASE}/tasks/${taskId}/checkpoints`);
    return parseOrThrow(res);
  },
  async getActiveTasks() {
    const res = await fetch(`${API_BASE}/agent/active-tasks`);
    return parseOrThrow(res);
  },
  async stopTask(taskId: string) {
    const res = await fetch(`${API_BASE}/agent/tasks/${taskId}/stop`, {
      method: 'POST',
    });
    return parseOrThrow(res);
  },
  // Updates
  getHealth() {
    return updateRequest<{ status: string; version: string }>('/health', { cache: 'no-store' });
  },
  getUpdateStatus() {
    return updateRequest<UpdateStatus>('/updates/status', { cache: 'no-store' });
  },
  checkForUpdates() {
    return updateRequest<CheckResult>('/updates/check?force=true', jsonInit('POST'));
  },
  installUpdate(expectedSha?: string, force: boolean = false) {
    return updateRequest<{ pending: unknown; restarting: boolean; manual_restart_required: boolean }>(
      '/updates/install', jsonInit('POST', { expected_sha: expectedSha ?? null, force }));
  },
  cancelUpdate() {
    return updateRequest<{ ok: boolean }>('/updates/cancel', jsonInit('POST'));
  },
  setUpdatePrefs(prefs: { auto_check?: boolean }) {
    return updateRequest<UpdateStatus>('/updates/prefs', jsonInit('PUT', prefs));
  },
  getWhatsNew() {
    return updateRequest<WhatsNew>('/updates/whats-new', { cache: 'no-store' });
  },
  ackWhatsNew() {
    return updateRequest<{ ok: boolean }>('/updates/whats-new/ack', jsonInit('POST'));
  },
  dismissUpdateResult() {
    return updateRequest<{ ok: boolean }>('/updates/dismiss-result', jsonInit('POST'));
  },
};

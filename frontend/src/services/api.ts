import type { ImageAttachment } from '../types';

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
  async sendMessage(sessionId: string, content: string, images: ImageAttachment[] = []) {
    const res = await fetch(`${API_BASE}/sessions/${sessionId}/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, images }),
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
  async getFiles(projectId: string, subpath: string = '.') {
    const res = await fetch(`${API_BASE}/projects/${projectId}/files?subpath=${encodeURIComponent(subpath)}`, { cache: 'no-store' });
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
  async getGitStatus(projectId: string) {
    const res = await fetch(`${API_BASE}/projects/${projectId}/git/status`, { cache: 'no-store' });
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
};
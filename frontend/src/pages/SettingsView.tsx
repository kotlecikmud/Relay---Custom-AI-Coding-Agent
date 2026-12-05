import React, { useEffect, useState, useRef } from 'react';
import { api } from '../services/api';
import { AgentPromptPanel } from '../components/AgentPromptPanel';
import { AccountModels } from '../components/AccountModels';
import { LocalAISetup } from '../components/LocalAISetup';
import { GhidraSettings } from '../components/GhidraSettings';
import { ReaSettings } from '../components/ReaSettings';
import { BundleSettings } from '../components/BundleSettings';
import { StepLimitSettings } from '../components/StepLimitSettings';
import { UpdatesSettings } from '../components/UpdatesSettings';
import { LanguageCard } from '../components/LanguageSwitch';
import { useI18n } from '../i18n';
import { useUpdateStore } from '../stores/useUpdateStore';
import { RateLimitField, parseDelay, type RateLimitValue } from '../components/RateLimitField';
import {
  Check,
  AlertCircle,
  Folder,
  ArrowRightLeft,
  X,
  Plus,
  Trash2,
  Edit2,
  Clock,
  CheckCircle,
} from 'lucide-react';

type SettingsTab = 'queue' | 'workspaces' | 'prompt' | 'local-ai' | 'ghidra' | 'rea' | 'bundle' | 'updates';

export const SettingsView: React.FC = () => {
  const { t } = useI18n();
  const requestedTab = useUpdateStore((s) => s.settingsTab);
  const clearRequestedTab = useUpdateStore((s) => s.setSettingsTab);
  const [activeTab, setActiveTab] = useState<SettingsTab>((requestedTab as SettingsTab) || 'queue');
  useEffect(() => { if (requestedTab) clearRequestedTab(null); }, [requestedTab, clearRequestedTab]);

  // Workspaces Directory State
  const [currentWorkspacesDir, setCurrentWorkspacesDir] = useState<string>('');
  const [newWorkspacesDirInput, setNewWorkspacesDirInput] = useState<string>('');
  const [showMigratePrompt, setShowMigratePrompt] = useState(false);
  const [migrationStatus, setMigrationStatus] = useState<any | null>(null);
  const [migratingModalOpen, setMigratingModalOpen] = useState(false);

  // Global Fallback Queue State
  const [fallbackAccounts, setFallbackAccounts] = useState<any[]>([]);
  const [isLoadingAccounts, setIsLoadingAccounts] = useState(true);
  const [showAddAccountModal, setShowAddAccountModal] = useState(false);
  const [editingAccount, setEditingAccount] = useState<any | null>(null);

  // Form inputs for Add
  const [newAccProvider, setNewAccProvider] = useState<string>('openai');
  const [newAccLabel, setNewAccLabel] = useState<string>('');
  const [newAccKey, setNewAccKey] = useState<string>('');
  const [newAccBaseUrl, setNewAccBaseUrl] = useState<string>('');
  const [newAccModel, setNewAccModel] = useState<string>('');

  // Form inputs for Edit
  const [editLabel, setEditLabel] = useState<string>('');
  const [editKey, setEditKey] = useState<string>('');
  const [editBaseUrl, setEditBaseUrl] = useState<string>('');
  const [editModel, setEditModel] = useState<string>('');
  const [editRate, setEditRate] = useState<RateLimitValue>({ mode: 'learn', seconds: '2' });
  const [newAccRate, setNewAccRate] = useState<RateLimitValue>({ mode: 'learn', seconds: '2' });
  // Gemini model suggestions (curated list first, replaced by live discovery results)
  const [geminiModels, setGeminiModels] = useState<{ name: string; status: string; note: string }[]>([]);
  const [groqModels, setGroqModels] = useState<{ name: string; status: string; note: string }[]>([]);
  const [discovering, setDiscovering] = useState(false);

  const STATUS_LABEL: Record<string, string> = {
    free_ok: 'free tier OK',
    unverified: 'unverified',
    untested: 'untested',
    unavailable_new_users: 'unavailable to new users',
    no_free_quota: 'no free quota (paid)',
    not_chat: 'not a chat model',
    chat_ok: 'chat OK',
    chat_limited: 'chat (specialised)',
    needs_terms: 'org must accept terms first',
  };

  const handleDiscoverGemini = async (data: { api_key?: string; account_id?: string }) => {
    setDiscovering(true);
    try {
      const res = await api.discoverGeminiModels(data);
      setGeminiModels(res.models || []);
      const ok = (res.models || []).filter((m: any) => m.status === 'free_ok').length;
      setStatusMsg({
        type: 'success',
        text: `Your key can see ${(res.models || []).length} text models (${ok} known free). Pick one from the Model Identifier suggestions.`,
      });
    } catch (err: any) {
      setStatusMsg({ type: 'error', text: err.message || 'Could not list Gemini models' });
    } finally {
      setDiscovering(false);
    }
  };

  const handleDiscoverGroq = async (data: { api_key?: string; account_id?: string }) => {
    setDiscovering(true);
    try {
      const res = await api.discoverGroqModels(data);
      setGroqModels(res.models || []);
      const ok = (res.models || []).filter((m: any) => m.status === 'chat_ok').length;
      setStatusMsg({
        type: 'success',
        text: `Your Groq key can see ${(res.models || []).length} chat models (${ok} known good for coding). Pick one from the Model Identifier suggestions.`,
      });
    } catch (err: any) {
      setStatusMsg({ type: 'error', text: err.message || 'Could not list Groq models' });
    } finally {
      setDiscovering(false);
    }
  };

  const handleUseModel = async (accountId: string, modelId: string) => {
    try {
      const res = await api.updateFallbackAccount(accountId, { default_model: modelId });
      if (res.verified === false) {
        setStatusMsg({ type: 'error', text: `Model ${modelId} did not pass the connection test: ${res.verification_error || 'unknown error'}` });
      } else {
        setStatusMsg({ type: 'success', text: res.verification_note || `Now using ${modelId} for this key.` });
      }
      await loadFallbackQueue();
    } catch (err: any) {
      setStatusMsg({ type: 'error', text: err.message || 'Could not change the model' });
    }
  };

  const [statusMsg, setStatusMsg] = useState<{ type: 'success' | 'error'; text: string } | null>(null);
  const migrationPollRef = useRef<any>(null);

  // Load initial settings
  useEffect(() => {
    loadWorkspacesDir();
    loadFallbackQueue();
    api.getGeminiKnownModels().then((r: any) => setGeminiModels(r.models || [])).catch(() => {});
    api.getGroqKnownModels().then((r: any) => setGroqModels(r.models || [])).catch(() => {});

    return () => {
      if (migrationPollRef.current) clearInterval(migrationPollRef.current);
    };
  }, []);

  const loadWorkspacesDir = async () => {
    try {
      const data = await api.getWorkspacesDir();
      setCurrentWorkspacesDir(data.current_path);
      setNewWorkspacesDirInput(data.current_path);
      if (data.migration && data.migration.status === 'migrating') {
        setMigrationStatus(data.migration);
        setMigratingModalOpen(true);
        startMigrationPolling();
      }
    } catch (err: any) {
      console.error(err);
    }
  };

  const loadFallbackQueue = async () => {
    setIsLoadingAccounts(true);
    try {
      const accounts = await api.getFallbackQueue();
      setFallbackAccounts(accounts);
    } catch (err: any) {
      console.error(err);
    } finally {
      setIsLoadingAccounts(false);
    }
  };

  // Migration Polling
  const startMigrationPolling = () => {
    if (migrationPollRef.current) clearInterval(migrationPollRef.current);
    migrationPollRef.current = setInterval(async () => {
      try {
        const status = await api.getMigrationStatus();
        setMigrationStatus(status);
        if (status.status !== 'migrating') {
          clearInterval(migrationPollRef.current);
          migrationPollRef.current = null;
          loadWorkspacesDir();
        }
      } catch (err) {
        console.error(err);
      }
    }, 500);
  };

  const handleUpdateWorkspacesDir = (migrate: boolean) => {
    setShowMigratePrompt(false);
    api
      .updateWorkspacesDir(newWorkspacesDirInput.trim(), migrate)
      .then((res) => {
        if (res.migrating) {
          setMigratingModalOpen(true);
          startMigrationPolling();
        } else {
          setCurrentWorkspacesDir(res.new_path);
          setStatusMsg({ type: 'success', text: 'Workspaces directory updated successfully.' });
        }
      })
      .catch((err) => {
        setStatusMsg({ type: 'error', text: err.message || 'Failed to update workspaces directory' });
      });
  };

  const handleCancelMigration = async () => {
    try {
      await api.cancelMigration();
    } catch (err: any) {
      console.error(err);
    }
  };

  // Fallback Queue Reorder
  const moveAccount = async (index: number, direction: 'up' | 'down') => {
    const newIdx = direction === 'up' ? index - 1 : index + 1;
    if (newIdx < 0 || newIdx >= fallbackAccounts.length) return;
    const reordered = [...fallbackAccounts];
    const [moved] = reordered.splice(index, 1);
    reordered.splice(newIdx, 0, moved);
    setFallbackAccounts(reordered);
    try {
      await api.reorderFallbackQueue(reordered.map((a) => a.id));
    } catch (err: any) {
      console.error(err);
      loadFallbackQueue();
    }
  };

  const handleDeleteAccount = async (id: string) => {
    try {
      await api.deleteFallbackAccount(id);
      setFallbackAccounts(fallbackAccounts.filter((a) => a.id !== id));
    } catch (err: any) {
      console.error(err);
    }
  };

  const [testingId, setTestingId] = useState<string | null>(null);

  const reportVerification = (res: any, okText: string) => {
    if (res?.verified === false) {
      setStatusMsg({
        type: 'error',
        text: `Connection test failed - account disabled until you edit/re-test it. ${res.verification_error || ''}`,
      });
    } else if (res?.verified === true) {
      setStatusMsg({
        type: 'success',
        text: `${okText} Connection verified (2+2 -> "${res.verification_reply ?? '4'}"${
          res.verified_model ? `, model ${res.verified_model}` : ''
        }).${res.verification_note ? ' ' + res.verification_note : ''}`,
      });
    } else {
      setStatusMsg({ type: 'success', text: okText });
    }
  };

  const handleTestAccount = async (id: string) => {
    setTestingId(id);
    try {
      const res = await api.testFallbackAccount(id);
      reportVerification(res, 'Account tested.');
      loadFallbackQueue();
    } catch (err: any) {
      setStatusMsg({ type: 'error', text: err.message || 'Connection test failed' });
    } finally {
      setTestingId(null);
    }
  };

  const handleOpenEditModal = (acc: any) => {
    setEditingAccount(acc);
    setEditLabel(acc.label || '');
    setEditKey('');
    setEditBaseUrl(acc.base_url || '');
    setEditModel(acc.default_model || '');
    // one value: the fixed delay (manual) or the delay in use right now (automatic)
    const shown = acc.rate_limit_delay_manual ? acc.rate_limit_delay_seconds : acc.rate_limit_delay_current ?? acc.rate_limit_delay_seconds;
    setEditRate({ mode: acc.rate_limit_delay_manual ? 'manual' : 'auto', seconds: String(shown ?? 2) });
  };

  const handleEditAccountSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingAccount) return;
    const delay = parseDelay(editRate.seconds);
    if (delay === null) {
      alert('Rate-limit delay: enter a number of seconds between 0 and 60.');
      return;
    }
    try {
      setStatusMsg({ type: 'success', text: 'Saving...' });
      const rate: Record<string, any> = {};
      const wasManual = !!editingAccount.rate_limit_delay_manual;
      const before = wasManual ? editingAccount.rate_limit_delay_seconds : editingAccount.rate_limit_delay_current ?? editingAccount.rate_limit_delay_seconds;
      if (delay !== before) rate.rate_limit_delay_seconds = delay;          // a new number overrides the current setting
      if ((editRate.mode === 'manual') !== wasManual) rate.rate_limit_delay_manual = editRate.mode === 'manual';
      const res = await api.updateFallbackAccount(editingAccount.id, {
        label: editLabel.trim() || undefined,
        api_key: editKey.trim() || undefined,
        base_url: editBaseUrl.trim() || undefined,
        default_model: editModel.trim() || undefined,
        ...rate,
      });
      setEditingAccount(null);
      loadFallbackQueue();
      reportVerification(res, 'Account updated.');
    } catch (err: any) {
      alert(err.message || 'Failed to update account');
    }
  };

  const handleAddAccountSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const newDelay = parseDelay(newAccRate.seconds);
    if (newDelay === null) {
      alert('Rate-limit delay: enter a number of seconds between 0 and 60.');
      return;
    }
    try {
      setStatusMsg({ type: 'success', text: 'Adding account and testing connection (asking "what is 2+2")...' });
      const res = await api.createFallbackAccount({
        provider_name: newAccProvider,
        label: newAccLabel.trim() || `${newAccProvider.toUpperCase()} Account`,
        api_key: newAccKey.trim() || undefined,
        base_url: newAccBaseUrl.trim() || undefined,
        default_model: newAccModel.trim() || undefined,
        priority_order: fallbackAccounts.length,
        enabled: true,
        rate_limit_delay_seconds: newDelay,
        rate_limit_delay_manual: newAccRate.mode === 'manual',
      });
      setNewAccRate({ mode: 'learn', seconds: '2' });
      setShowAddAccountModal(false);
      setNewAccLabel('');
      setNewAccKey('');
      setNewAccBaseUrl('');
      setNewAccModel('');
      loadFallbackQueue();
      reportVerification(res, 'Account added to queue.');
    } catch (err: any) {
      alert(err.message || 'Failed to add account');
    }
  };

  return (
    <div className="flex-1 bg-slate-900 text-slate-100 p-8 overflow-y-auto">
      <datalist id="gemini-model-suggestions">
        {geminiModels.map((m) => (
          <option key={m.name} value={m.name}>
            {STATUS_LABEL[m.status] || m.status}
            {m.note ? ` - ${m.note}` : ''}
          </option>
        ))}
      </datalist>
      <datalist id="groq-model-suggestions">
        {groqModels
          .filter((m) => m.status !== 'not_chat' && m.status !== 'needs_terms')
          .map((m) => (
            <option key={m.name} value={m.name}>
              {STATUS_LABEL[m.status] || m.status}
              {m.note ? ` - ${m.note}` : ''}
            </option>
          ))}
      </datalist>
      <div className="max-w-5xl mx-auto space-y-6">
        <div>
          <h1 className="text-3xl font-bold tracking-tight">Workstation Settings</h1>
          <p className="text-slate-400 text-sm mt-1">
            Configure global AI provider fallback order, multi-account credentials, and system workspaces directory.
          </p>
        </div>

        {statusMsg && (
          <div
            className={`p-4 rounded-xl text-sm flex items-center justify-between ${
              statusMsg.type === 'success'
                ? 'bg-emerald-950/50 border border-emerald-700/50 text-emerald-200'
                : 'bg-red-950/50 border border-red-700/50 text-red-200'
            }`}
          >
            <div className="flex items-center gap-2">
              {statusMsg.type === 'success' ? <Check className="w-4 h-4" /> : <AlertCircle className="w-4 h-4" />}
              {statusMsg.text}
            </div>
            <button onClick={() => setStatusMsg(null)} className="hover:opacity-75">
              <X className="w-4 h-4" />
            </button>
          </div>
        )}

        {/* Navigation Tabs */}
        <div className="flex flex-wrap gap-x-4 gap-y-2 border-b border-slate-800 pb-3">
          <button
            onClick={() => setActiveTab('queue')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'queue' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            {t('settings.tab.queue')} ({fallbackAccounts.length})
          </button>
          <button
            onClick={() => setActiveTab('local-ai')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'local-ai' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            {t('settings.tab.localAi')}
          </button>
          <button
            onClick={() => setActiveTab('ghidra')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'ghidra' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            Ghidra
          </button>
          <button
            onClick={() => setActiveTab('rea')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'rea' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            REA
          </button>
          <button
            onClick={() => setActiveTab('workspaces')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'workspaces' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            {t('settings.tab.workspaces')}
          </button>
          <button
            onClick={() => setActiveTab('bundle')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'bundle' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            {t('settings.tab.bundle')}
          </button>
          <button
            onClick={() => setActiveTab('prompt')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'prompt' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            {t('settings.tab.prompt')}
          </button>
          <button
            onClick={() => setActiveTab('updates')}
            className={`px-4 py-2 font-medium rounded-xl text-sm transition-colors ${
              activeTab === 'updates' ? 'bg-indigo-600 text-white' : 'text-slate-400 hover:text-white'
            }`}
          >
            {t('settings.tab.updates')}
          </button>
        </div>

        <LanguageCard />

        {/* Tab 1: Global Fallback Queue */}
        {activeTab === 'queue' && (
          <div className="space-y-6">
            <StepLimitSettings />
            <div className="bg-slate-950 border border-slate-800 rounded-2xl p-6 space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-slate-800/80 pb-4">
                <div>
                  <h2 className="text-lg font-semibold">Global AI Provider Priority Queue</h2>
                  <p className="text-xs text-slate-400 mt-0.5">
                    Centralized availability manager. All API keys are managed here. When an account runs out of quota or hits a rate limit,
                    the agent switches automatically to the next available account.
                  </p>
                </div>
                <button
                  onClick={() => setShowAddAccountModal(true)}
                  className="inline-flex items-center gap-1.5 bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium px-3.5 py-2 rounded-xl transition-all shadow-md shadow-indigo-600/20 shrink-0"
                >
                  <Plus className="w-4 h-4" /> Add Provider Account
                </button>
              </div>

              {isLoadingAccounts ? (
                <div className="flex flex-col items-center justify-center py-16 gap-3 text-slate-400">
                  <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-indigo-500" />
                  <p className="text-xs">Loading API Provider accounts...</p>
                </div>
              ) : fallbackAccounts.length === 0 ? (
                <div className="text-center py-10 border border-dashed border-slate-800 rounded-xl text-slate-500 text-xs">
                  <p>No fallback queue accounts configured yet.</p>
                  <p className="text-slate-600 mt-1">
                    Add your accounts (OpenAI Account 1, Claude, Gemini, Groq, etc.) to start using AI models.
                  </p>
                </div>
              ) : (
                <div className="space-y-2">
                  {fallbackAccounts.map((acc, idx) => (
                    <div
                      key={acc.id}
                      className="bg-slate-900/60 border border-slate-800 hover:border-slate-700 rounded-xl transition-all"
                    >
                    <div className="flex items-center justify-between p-3.5">
                      <div className="flex items-center gap-3">
                        <div className="flex flex-col gap-1 text-slate-500">
                          <button
                            disabled={idx === 0}
                            onClick={() => moveAccount(idx, 'up')}
                            className="hover:text-slate-200 disabled:opacity-20 p-0.5"
                          >
                            ▲
                          </button>
                          <button
                            disabled={idx === fallbackAccounts.length - 1}
                            onClick={() => moveAccount(idx, 'down')}
                            className="hover:text-slate-200 disabled:opacity-20 p-0.5"
                          >
                            ▼
                          </button>
                        </div>

                        <div className="flex items-center gap-2 font-mono text-xs text-slate-500 w-6">
                          #{idx + 1}
                        </div>

                        <div>
                          <div className="flex items-center gap-2">
                            <span className="font-semibold text-sm text-slate-200">{acc.label}</span>
                            <span className="text-[10px] uppercase font-mono px-2 py-0.5 rounded bg-slate-800 text-indigo-300">
                              {acc.provider_name}
                            </span>
                            {acc.default_model && (
                              <span className="text-[10px] font-mono text-slate-400">({acc.default_model})</span>
                            )}
                          </div>
                          {acc.base_url && (
                            <p className="text-[11px] text-slate-500 font-mono mt-0.5">{acc.base_url}</p>
                          )}
                          {/* Real per-key usage: only what this key actually spent / what the provider reported */}
                          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] font-mono text-slate-400">
                            <span title={`${(acc.prompt_tokens || 0).toLocaleString()} prompt + ${(acc.completion_tokens || 0).toLocaleString()} completion`}>
                              Tokens used: <span className="text-slate-200">{(acc.tokens_used || 0).toLocaleString()}</span>
                            </span>
                            <span>
                              last 24h: <span className="text-slate-200">{(acc.tokens_24h || 0).toLocaleString()}</span>
                            </span>
                            <span>
                              requests: <span className="text-slate-200">{(acc.requests || 0).toLocaleString()}</span>
                            </span>
                            {acc.request_token_limit ? (
                              <span className="text-amber-400/80">max {acc.request_token_limit.toLocaleString()} tokens/request</span>
                            ) : null}
                          </div>
                          <div className="mt-1 flex items-center gap-2">
                            {acc.quota_used_percent !== null && acc.quota_used_percent !== undefined ? (
                              <>
                                <span className="text-[10px] font-mono text-slate-400">Limit used:</span>
                                <div className="w-32 bg-slate-800 h-1.5 rounded-full overflow-hidden border border-slate-700">
                                  <div
                                    className={`h-full rounded-full ${
                                      acc.quota_used_percent > 85 ? 'bg-red-500' : acc.quota_used_percent > 60 ? 'bg-amber-500' : 'bg-indigo-500'
                                    }`}
                                    style={{ width: `${acc.quota_used_percent}%` }}
                                  />
                                </div>
                                <span className="text-[10px] font-mono text-slate-300">{acc.quota_used_percent}%</span>
                                {acc.quota_basis && <span className="text-[10px] text-slate-500">({acc.quota_basis})</span>}
                              </>
                            ) : (
                              <span className="text-[10px] text-slate-500">Limit: not reported by the provider yet (appears after the first request)</span>
                            )}
                          </div>
                        </div>
                      </div>

                      <div className="flex items-center gap-3">
                        {acc.status === 'error' || (!acc.enabled && acc.status !== 'rate_limited') ? (
                          <div className="text-right max-w-[260px]">
                            <span className="text-[11px] bg-red-950/60 border border-red-800/60 text-red-300 px-2.5 py-1 rounded-full inline-flex items-center gap-1 font-medium">
                              Disabled - connection failed
                            </span>
                            {acc.rate_limit_reason && (
                              <p className="text-[10px] text-red-400/80 font-mono mt-0.5 break-words line-clamp-3" title={acc.rate_limit_reason}>
                                {acc.rate_limit_reason}
                              </p>
                            )}
                          </div>
                        ) : acc.status === 'available' ? (
                          <span className="text-[11px] bg-emerald-950/60 border border-emerald-800/60 text-emerald-300 px-2.5 py-1 rounded-full flex items-center gap-1 font-medium">
                            <CheckCircle className="w-3 h-3" /> Available
                          </span>
                        ) : (
                          <div className="text-right">
                            <span className="text-[11px] bg-amber-950/60 border border-amber-800/60 text-amber-300 px-2.5 py-1 rounded-full flex items-center gap-1 font-medium">
                              <Clock className="w-3 h-3" /> Rate Limited / Quota
                            </span>
                            {acc.reset_at && (
                              <p className="text-[10px] text-amber-400/80 font-mono mt-0.5">
                                Resets at {new Date(acc.reset_at).toLocaleTimeString()}
                              </p>
                            )}
                          </div>
                        )}

                        <button
                          onClick={() => handleTestAccount(acc.id)}
                          disabled={testingId === acc.id}
                          className="text-[11px] px-2 py-1 text-slate-400 hover:text-emerald-300 hover:bg-emerald-950/40 rounded-lg transition-colors disabled:opacity-50"
                          title="Send 'what is 2+2' to verify the connection"
                        >
                          {testingId === acc.id ? 'Testing...' : 'Test'}
                        </button>

                        <button
                          onClick={() => handleOpenEditModal(acc)}
                          className="p-1.5 text-slate-500 hover:text-indigo-400 hover:bg-indigo-950/40 rounded-lg transition-colors"
                          title="Edit Account & Key"
                        >
                          <Edit2 className="w-4 h-4" />
                        </button>

                        <button
                          onClick={() => handleDeleteAccount(acc.id)}
                          className="p-1.5 text-slate-500 hover:text-red-400 hover:bg-red-950/40 rounded-lg transition-colors"
                          title="Remove Account"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      </div>
                    </div>
                    <AccountModels account={acc} onUseModel={handleUseModel} />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}

        {/* Tab 3: Agent system prompt & rules */}
        {activeTab === 'prompt' && <AgentPromptPanel onStatus={setStatusMsg} />}
        {activeTab === 'local-ai' && <LocalAISetup />}

        {activeTab === 'ghidra' && <GhidraSettings />}
        {activeTab === 'rea' && <ReaSettings />}
        {activeTab === 'bundle' && <BundleSettings />}
        {activeTab === 'updates' && <UpdatesSettings />}

        {/* Tab 2: Workspaces Directory */}
        {activeTab === 'workspaces' && (
          <div className="bg-slate-950 border border-slate-800 rounded-2xl p-6 space-y-6">
            <div>
              <h2 className="text-lg font-semibold flex items-center gap-2">
                <Folder className="w-5 h-5 text-indigo-400" /> Workspaces Root Directory
              </h2>
              <p className="text-xs text-slate-400 mt-1">
                Configure the main directory where projects (empty workspaces, cloned repositories) are stored.
                You can change it to any absolute path on the system.
              </p>
            </div>

            <div className="space-y-4 max-w-2xl">
              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1">
                  Current Workspaces Path
                </label>
                <div className="p-3 bg-slate-900 border border-slate-800 rounded-xl font-mono text-xs text-indigo-300 break-all">
                  {currentWorkspacesDir || 'Loading...'}
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1">
                  New Absolute Directory Path
                </label>
                <input
                  type="text"
                  value={newWorkspacesDirInput}
                  onChange={(e) => setNewWorkspacesDirInput(e.target.value)}
                  placeholder="/absolute/path/to/projects"
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3.5 py-2.5 text-sm font-mono text-slate-100 focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <button
                  type="button"
                  disabled={!newWorkspacesDirInput.trim() || newWorkspacesDirInput === currentWorkspacesDir}
                  onClick={() => setShowMigratePrompt(true)}
                  className="bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white font-medium px-4 py-2 rounded-xl text-sm flex items-center gap-2 transition-all shadow-md shadow-indigo-600/20"
                >
                  <ArrowRightLeft className="w-4 h-4" /> Save Directory Setting
                </button>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Modal: Migration Prompt */}
      {showMigratePrompt && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-md p-6 space-y-4 shadow-2xl">
            <h3 className="text-lg font-semibold text-slate-100">Move Existing Projects?</h3>
            <p className="text-xs text-slate-300 leading-relaxed">
              Would you like to automatically migrate and move all existing projects inside the current directory
              to your new destination?
            </p>
            <div className="p-3 bg-slate-900/60 rounded-xl text-xs space-y-1 font-mono text-slate-400">
              <p>From: {currentWorkspacesDir}</p>
              <p className="text-indigo-300">To: {newWorkspacesDirInput}</p>
            </div>
            <p className="text-[11px] text-slate-500">
              Migration copies all files first, verifies their integrity, and only removes the old files when finished.
              You can safely cancel at any time.
            </p>
            <div className="flex justify-end gap-3 pt-2">
              <button
                onClick={() => handleUpdateWorkspacesDir(false)}
                className="px-4 py-2 rounded-xl text-xs font-medium text-slate-400 hover:text-white hover:bg-slate-900 transition-colors"
              >
                No, Change Path Only
              </button>
              <button
                onClick={() => handleUpdateWorkspacesDir(true)}
                className="bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-2 rounded-xl text-xs font-medium transition-colors"
              >
                Yes, Move Projects
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal: Migration Progress & Cancellation */}
      {migratingModalOpen && migrationStatus && (
        <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-md p-6 space-y-5 shadow-2xl">
            <div>
              <h3 className="text-lg font-semibold text-slate-100">
                {migrationStatus.status === 'migrating'
                  ? 'Migrating Workspaces...'
                  : migrationStatus.status === 'completed'
                  ? 'Migration Completed!'
                  : migrationStatus.status === 'cancelled'
                  ? 'Migration Cancelled'
                  : 'Migration Failed'}
              </h3>
              <p className="text-xs text-slate-400 mt-1">
                {migrationStatus.status === 'migrating'
                  ? 'Copying project files to new destination and verifying integrity...'
                  : migrationStatus.status === 'completed'
                  ? 'All files safely moved and verified.'
                  : migrationStatus.error || 'Operation terminated.'}
              </p>
            </div>

            {/* Progress Bar */}
            <div className="space-y-2">
              <div className="w-full bg-slate-900 rounded-full h-3 overflow-hidden border border-slate-800">
                <div
                  className="bg-indigo-600 h-full transition-all duration-300 rounded-full"
                  style={{ width: `${migrationStatus.progress_percent || 0}%` }}
                />
              </div>

              <div className="flex justify-between text-xs text-slate-400 font-mono">
                <span>{migrationStatus.progress_percent || 0}%</span>
                <span>
                  {migrationStatus.copied_files || 0} / {migrationStatus.total_files || 0} files
                </span>
                {migrationStatus.status === 'migrating' && (
                  <span>~{migrationStatus.estimated_seconds_left || 0}s remaining</span>
                )}
              </div>
            </div>

            <div className="flex justify-end gap-3 pt-2">
              {migrationStatus.status === 'migrating' ? (
                <button
                  onClick={handleCancelMigration}
                  className="bg-red-600/80 hover:bg-red-600 text-white px-4 py-2 rounded-xl text-xs font-medium transition-colors"
                >
                  Cancel Migration
                </button>
              ) : (
                <button
                  onClick={() => setMigratingModalOpen(false)}
                  className="bg-slate-800 hover:bg-slate-700 text-white px-4 py-2 rounded-xl text-xs font-medium transition-colors"
                >
                  Close
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Modal: Add Provider Account */}
      {showAddAccountModal && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-md p-6 space-y-4 shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-800 pb-3">
              <h3 className="text-base font-semibold text-slate-100">Add Account to Fallback Queue</h3>
              <button onClick={() => setShowAddAccountModal(false)} className="text-slate-400 hover:text-white">
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleAddAccountSubmit} className="space-y-3 text-xs">
              <div>
                <label className="block text-slate-300 font-medium mb-1">AI Provider</label>
                <select
                  value={newAccProvider}
                  onChange={(e) => setNewAccProvider(e.target.value)}
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 focus:outline-none"
                >
                  <option value="openai">OpenAI ChatGPT</option>
                  <option value="anthropic">Anthropic Claude</option>
                  <option value="gemini">Google Gemini</option>
                  <option value="groq">Groq</option>
                  <option value="mock">Mock Engine</option>
                  <option value="local_qwen">Local Qwen (Ollama)</option>
                  <option value="vllm">vLLM</option>
                  <option value="lmstudio">LM Studio</option>
                </select>
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">Account Label</label>
                <input
                  type="text"
                  required
                  value={newAccLabel}
                  onChange={(e) => setNewAccLabel(e.target.value)}
                  placeholder="e.g. OpenAI (Account 1) or Claude Team"
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">API Key</label>
                <input
                  type="password"
                  value={newAccKey}
                  onChange={(e) => setNewAccKey(e.target.value)}
                  placeholder={newAccProvider === 'groq' ? 'gsk_...' : 'sk-...'}
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">Custom Base URL (Optional)</label>
                <input
                  type="text"
                  value={newAccBaseUrl}
                  onChange={(e) => setNewAccBaseUrl(e.target.value)}
                  placeholder={newAccProvider === 'groq' ? 'https://api.groq.com/openai/v1' : 'https://api.openai.com/v1'}
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">
                  Model Identifier <span className="text-slate-500 font-normal">(Optional — defaults to recommended model)</span>
                </label>
                <input
                  type="text"
                  value={newAccModel}
                  list={
                    newAccProvider === 'gemini'
                      ? 'gemini-model-suggestions'
                      : newAccProvider === 'groq'
                        ? 'groq-model-suggestions'
                        : undefined
                  }
                  onChange={(e) => setNewAccModel(e.target.value)}
                  placeholder="e.g. gpt-4o, claude-3-5-sonnet, gemini-flash-latest, openai/gpt-oss-120b"
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
                />
                <p className="text-[10px] text-slate-500 mt-0.5">
                  Leave blank to automatically use (and, for Gemini and Groq, auto-detect) a working model for this provider.
                </p>
                {newAccProvider === 'gemini' && (
                  <button
                    type="button"
                    disabled={discovering}
                    onClick={() => handleDiscoverGemini({ api_key: newAccKey.trim() || undefined })}
                    className="mt-2 text-[11px] px-2.5 py-1 rounded-lg border border-slate-700 text-indigo-300 hover:bg-indigo-950/40 disabled:opacity-50"
                  >
                    {discovering ? 'Discovering...' : 'Discover models for this key'}
                  </button>
                )}
                {newAccProvider === 'groq' && (
                  <button
                    type="button"
                    disabled={discovering}
                    onClick={() => handleDiscoverGroq({ api_key: newAccKey.trim() || undefined })}
                    className="mt-2 text-[11px] px-2.5 py-1 rounded-lg border border-slate-700 text-indigo-300 hover:bg-indigo-950/40 disabled:opacity-50"
                  >
                    {discovering ? 'Discovering...' : 'Discover models for this key'}
                  </button>
                )}
              </div>

              <RateLimitField value={newAccRate} onChange={setNewAccRate} />

              <div className="flex justify-end gap-3 pt-3">
                <button
                  type="button"
                  onClick={() => setShowAddAccountModal(false)}
                  className="px-4 py-2 rounded-xl text-slate-400 hover:text-white hover:bg-slate-900"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-2 rounded-xl font-medium"
                >
                  Add to Queue
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: Edit Provider Account */}
      {editingAccount && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-md p-6 space-y-4 shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-800 pb-3">
              <h3 className="text-base font-semibold text-slate-100">
                Edit {editingAccount.provider_name.toUpperCase()} Account
              </h3>
              <button onClick={() => setEditingAccount(null)} className="text-slate-400 hover:text-white">
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleEditAccountSubmit} className="space-y-3 text-xs">
              <div>
                <label className="block text-slate-300 font-medium mb-1">Account Label</label>
                <input
                  type="text"
                  required
                  value={editLabel}
                  onChange={(e) => setEditLabel(e.target.value)}
                  placeholder="Account Label"
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">
                  API Key{' '}
                  <span className="text-slate-500 font-normal">
                    {editingAccount.has_key ? '(Leave empty to keep existing key)' : '(Optional)'}
                  </span>
                </label>
                <input
                  type="password"
                  value={editKey}
                  onChange={(e) => setEditKey(e.target.value)}
                  placeholder={editingAccount.has_key ? '••••••••••••••••' : 'Enter API Key'}
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">Base URL (Optional)</label>
                <input
                  type="text"
                  value={editBaseUrl}
                  onChange={(e) => setEditBaseUrl(e.target.value)}
                  placeholder="Default endpoint"
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-slate-300 font-medium mb-1">
                  Model Identifier <span className="text-slate-500 font-normal">(Optional)</span>
                </label>
                <input
                  type="text"
                  value={editModel}
                  list={
                    editingAccount?.provider_name === 'gemini'
                      ? 'gemini-model-suggestions'
                      : editingAccount?.provider_name === 'groq'
                        ? 'groq-model-suggestions'
                        : undefined
                  }
                  onChange={(e) => setEditModel(e.target.value)}
                  placeholder="e.g. gpt-4o, claude-3-5-sonnet, gemini-flash-latest, openai/gpt-oss-120b"
                  className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
                />
              
                {editingAccount?.provider_name === 'gemini' && (
                  <button
                    type="button"
                    disabled={discovering}
                    onClick={() =>
                      handleDiscoverGemini({
                        api_key: editKey.trim() || undefined,
                        account_id: editKey.trim() ? undefined : editingAccount.id,
                      })
                    }
                    className="mt-2 text-[11px] px-2.5 py-1 rounded-lg border border-slate-700 text-indigo-300 hover:bg-indigo-950/40 disabled:opacity-50"
                  >
                    {discovering ? 'Discovering...' : 'Discover models for this key'}
                  </button>
                )}
                {editingAccount?.provider_name === 'groq' && (
                  <button
                    type="button"
                    disabled={discovering}
                    onClick={() =>
                      handleDiscoverGroq({
                        api_key: editKey.trim() || undefined,
                        account_id: editKey.trim() ? undefined : editingAccount.id,
                      })
                    }
                    className="mt-2 text-[11px] px-2.5 py-1 rounded-lg border border-slate-700 text-indigo-300 hover:bg-indigo-950/40 disabled:opacity-50"
                  >
                    {discovering ? 'Discovering...' : 'Discover models for this key'}
                  </button>
                )}
              </div>

              <RateLimitField
                value={editRate}
                onChange={setEditRate}
                info={{
                  current: editingAccount.rate_limit_delay_current,
                  samples: editingAccount.rate_limit_samples,
                }}
              />

              <div className="flex justify-end gap-3 pt-3">
                <button
                  type="button"
                  onClick={() => setEditingAccount(null)}
                  className="px-4 py-2 rounded-xl text-slate-400 hover:text-white hover:bg-slate-900"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-2 rounded-xl font-medium"
                >
                  Save Changes
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};

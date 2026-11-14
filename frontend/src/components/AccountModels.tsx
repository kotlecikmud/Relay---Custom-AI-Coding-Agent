import React, { useState } from 'react';
import { api } from '../services/api';
import type { AccountModel, AccountModelsResponse, ProviderAccountInfo } from '../types';
import { ChevronDown, ChevronRight, RefreshCw } from 'lucide-react';

/** Expandable list of every model ID a single API key can use, with the tokens this key spent on each. */
export const AccountModels: React.FC<{
  account: ProviderAccountInfo;
  onUseModel: (accountId: string, modelId: string) => Promise<void> | void;
}> = ({ account, onUseModel }) => {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<AccountModelsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const [onlyChat, setOnlyChat] = useState(true);
  const [busyModel, setBusyModel] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  const load = async (refresh = false) => {
    setLoading(true);
    setError(null);
    try {
      setData(await api.getAccountModels(account.id, refresh));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && !data) load(false);
  };

  const copy = (id: string) => {
    navigator.clipboard?.writeText(id).then(() => {
      setCopied(id);
      window.setTimeout(() => setCopied((c) => (c === id ? null : c)), 1200);
    });
  };

  const use = async (id: string) => {
    setBusyModel(id);
    try {
      await onUseModel(account.id, id);
      setData((d) => (d ? { ...d, current_model: id } : d));
    } finally {
      setBusyModel(null);
    }
  };

  const all: AccountModel[] = data?.models ?? [];
  const chatCount = all.filter((m) => m.kind === 'chat').length;
  const shown = all.filter((m) => (!onlyChat || m.kind === 'chat') && m.id.toLowerCase().includes(filter.toLowerCase()));
  const current = data?.current_model ?? account.default_model;

  return (
    <div className="border-t border-slate-800/80">
      <button
        onClick={toggle}
        className="w-full flex items-center gap-1.5 px-3.5 py-2 text-[11px] text-slate-400 hover:text-slate-200 text-left"
      >
        {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
        <span>Models available to this key</span>
        {data && (
          <span className="text-slate-500">
            ({chatCount} chat{all.length > chatCount ? `, ${all.length - chatCount} other` : ''})
          </span>
        )}
      </button>

      {open && (
        <div className="px-3.5 pb-3 space-y-2">
          <div className="flex items-center gap-2">
            <input
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="Filter by model ID…"
              className="flex-1 bg-slate-950 border border-slate-800 rounded-lg px-2.5 py-1 text-[11px] font-mono text-slate-200 focus:outline-none focus:border-indigo-500"
            />
            <label className="flex items-center gap-1 text-[11px] text-slate-400 shrink-0">
              <input type="checkbox" checked={onlyChat} onChange={(e) => setOnlyChat(e.target.checked)} />
              chat models only
            </label>
            <button
              onClick={() => load(true)}
              disabled={loading}
              className="p-1.5 text-slate-400 hover:text-slate-100 disabled:opacity-40"
              title="Ask the provider again"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
          </div>

          {error && <p className="text-[11px] text-red-300 font-mono break-words">{error}</p>}
          {loading && !data && <p className="text-[11px] text-slate-500">Asking {account.provider_name} which models this key can use…</p>}

          {data && shown.length === 0 && !error && <p className="text-[11px] text-slate-500">No models match.</p>}

          <div className="max-h-72 overflow-y-auto space-y-1 pr-1">
            {shown.map((m) => (
              <div
                key={m.id}
                className={`flex items-center justify-between gap-3 rounded-lg border px-2.5 py-1.5 ${
                  m.id === current ? 'border-indigo-500/60 bg-indigo-950/30' : 'border-slate-800 bg-slate-950/60'
                }`}
              >
                <div className="min-w-0">
                  <button
                    onClick={() => copy(m.id)}
                    className="font-mono text-[11.5px] text-slate-100 hover:text-indigo-300 truncate max-w-full text-left"
                    title="Click to copy the model ID"
                  >
                    {m.id}
                  </button>
                  {copied === m.id && <span className="ml-2 text-[10px] text-emerald-400">copied</span>}
                  <div className="flex flex-wrap items-center gap-x-2 text-[10px] text-slate-500">
                    {m.kind === 'other' && <span className="text-amber-400/80">not a chat model</span>}
                    {m.id === current && <span className="text-indigo-300">in use</span>}
                    {m.context_window ? <span>{m.context_window.toLocaleString()} ctx</span> : null}
                    {m.max_output ? <span>{m.max_output.toLocaleString()} max out</span> : null}
                    {m.owned_by ? <span>{m.owned_by}</span> : null}
                    {m.note ? <span className="truncate max-w-[280px]" title={m.note}>{m.note}</span> : null}
                    {m.tokens_used > 0 && (
                      <span className="text-slate-300">
                        {m.tokens_used.toLocaleString()} tokens used · {m.requests} req
                      </span>
                    )}
                  </div>
                </div>
                {m.kind === 'chat' && m.id !== current && (
                  <button
                    onClick={() => use(m.id)}
                    disabled={busyModel !== null}
                    className="shrink-0 text-[10.5px] px-2 py-1 rounded-lg bg-slate-800 hover:bg-indigo-600 text-slate-200 disabled:opacity-40"
                    title="Make this the model used with this key (the key is re-tested)"
                  >
                    {busyModel === m.id ? 'Testing…' : 'Use'}
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};

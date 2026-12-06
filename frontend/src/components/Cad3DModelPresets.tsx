import React, { useEffect, useState } from 'react';
import { Box, CheckCircle2, Download, Loader2 } from 'lucide-react';
import { api } from '../services/api';

type Preset = {
  id: string; name: string; runtime: 'ollama' | 'openai-compatible'; role: string; vision: boolean; tool_calling: 'yes' | 'check' | 'no';
  vram_gb?: number; note: string; source?: string; serve?: string;
};

const TOOL_LABEL: Record<Preset['tool_calling'], string> = {
  yes: 'tool calling: yes',
  check: 'tool calling: run the inference test',
  no: 'no tool calling (not an agent on its own)',
};

type Props = { provider: 'ollama' | 'lmstudio'; baseUrl: string; installed: string[]; onPulled: (model: string) => void };
type Progress = { model: string; pct: number | null; status: string };

export const Cad3DModelPresets: React.FC<Props> = ({ provider, baseUrl, installed, onPulled }) => {
  const [presets, setPresets] = useState<Preset[] | null>(null);
  const [loadError, setLoadError] = useState('');
  const [progress, setProgress] = useState<Progress | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  // The recommended models come from the backend (providers/model_catalog.py): one list, checked against the upstream model cards
  useEffect(() => {
    api.get3dModels().then((r: any) => setPresets(r.models || [])).catch((e: any) => setLoadError(e?.message || 'Could not load the model list'));
  }, []);
  const ollamaPresets = (presets || []).filter((p) => p.runtime === 'ollama');
  const customPresets = (presets || []).filter((p) => p.runtime !== 'ollama');
  const isInstalled = (id: string) => installed.some((m) => m === id || m === `${id}:latest` || m.split(':')[0] === id);

  const pull = async (preset: Preset) => {
    setMessage(null);
    setProgress({ model: preset.id, pct: null, status: 'starting…' });
    let failed: string | null = null;
    try {
      const root = baseUrl.replace(/\/v1\/?$/, '').replace(/\/$/, '');
      await api.pullOllamaModel(preset.id, (p) => {
        if (p.error) failed = p.error;
        const pct = p.total && p.completed != null ? Math.min(100, Math.round((p.completed / p.total) * 100)) : null;
        setProgress({ model: preset.id, pct, status: p.status || '' });
      }, root);
      if (failed) throw new Error(failed);
      setMessage({ ok: true, text: `${preset.id} is installed. It is selected in the wizard above; run the inference test, then add it to the provider queue.` });
      onPulled(preset.id);
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Download failed' });
    } finally {
      setProgress(null);
    }
  };

  return (
    <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
      <div className="flex items-center gap-3">
        <div className="rounded-xl bg-indigo-500/15 p-3"><Box className="h-5 w-5 text-indigo-300" /></div>
        <div>
          <h3 className="font-semibold">3D &amp; CAD local models</h3>
          <p className="text-sm text-slate-400">For the 3D Modeling mode (SolidCraft / Blender). One click downloads a model into Ollama and selects it above.</p>
        </div>
      </div>

      {provider !== 'ollama' && <p className="text-sm text-amber-300">Choose Ollama above to download these presets with one click. With LM Studio, download an equivalent model inside LM Studio.</p>}

      <ul className="space-y-2">
        {loadError && <li className="text-sm text-red-300">{loadError}</li>}
        {ollamaPresets.map((p) => {
          const have = isInstalled(p.id);
          const active = progress?.model === p.id;
          return (
            <li key={p.id} className="rounded-lg bg-slate-900 p-3 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium text-slate-100">
                    {p.name} <code className="text-xs text-indigo-300">{p.id}</code>
                    {p.vision && <span className="ml-2 rounded bg-slate-800 px-1.5 py-px text-[10px] uppercase text-slate-400">vision</span>}
                  </div>
                  <div className="text-xs text-slate-400">{p.role} · {TOOL_LABEL[p.tool_calling]}{p.vram_gb ? ` · about ${p.vram_gb} GB of VRAM / RAM` : ''}</div>
                </div>
                {have ? (
                  <span className="inline-flex items-center gap-1 text-xs text-emerald-400"><CheckCircle2 className="h-4 w-4" /> installed</span>
                ) : (
                  <button onClick={() => pull(p)} disabled={provider !== 'ollama' || !!progress}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">
                    {active ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />} {active ? 'Downloading…' : 'Download'}
                  </button>
                )}
                {have && <button onClick={() => onPulled(p.id)} className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-white">Select</button>}
              </div>
              <p className="text-xs text-slate-500">{p.note}</p>
              {active && (
                <div className="space-y-1">
                  <div className="h-1.5 w-full overflow-hidden rounded bg-slate-800">
                    <div className="h-full bg-indigo-500 transition-all" style={{ width: `${progress?.pct ?? 5}%` }} />
                  </div>
                  <div className="text-[11px] text-slate-400">{progress?.status}{progress?.pct != null ? ` — ${progress.pct}%` : ''}</div>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {message && <div className={`rounded-lg border p-3 text-sm ${message.ok ? 'border-emerald-700 bg-emerald-950/30 text-emerald-200' : 'border-red-700 bg-red-950/30 text-red-200'}`}>{message.text}</div>}

      <details className="text-sm text-slate-300">
        <summary className="cursor-pointer text-slate-200">Specialist models on your own server (vLLM …)</summary>
        <div className="mt-3 space-y-3">
          {customPresets.map((p) => (
            <div key={p.id}>
              <div className="font-medium">
                {p.name}{' '}
                {p.source ? <a className="text-xs text-indigo-300 underline" href={p.source} target="_blank" rel="noreferrer">{p.id}</a> : <code className="text-xs text-indigo-300">{p.id}</code>}
              </div>
              <p className="text-xs text-slate-400">{p.role}. {p.note} {p.serve && <>Serve it with <code>{p.serve}</code>.</>}</p>
            </div>
          ))}
          <p className="text-xs text-slate-400">
            To use such a server in Relay: Settings → provider queue → add a provider of type <strong>vLLM</strong> with the server URL (default
            <code> http://localhost:8000/v1</code>) and the model name. Single-purpose generators are usually <em>not</em> tool-calling models, so let a tool-calling model
            (Qwen2.5-Coder) drive the agent loop; the inference test above reports whether a model is agent-ready.
          </p>
        </div>
      </details>
    </div>
  );
};

import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { CheckCircle2, Circle, Loader2, RefreshCw, Server, Zap } from 'lucide-react';
import { Cad3DModelPresets } from './Cad3DModelPresets';

type Provider = 'ollama' | 'lmstudio';
type Diagnostics = {
  provider: Provider; base_url: string; api_url: string; ready: boolean; note: string;
  checks: { id: string; label: string; ok: boolean; detail: string }[];
  models: { id: string; size?: number }[];
};

const DEFAULT_URL: Record<Provider, string> = {
  ollama: 'http://localhost:11434',
  lmstudio: 'http://localhost:1234/v1',
};

export const LocalAISetup: React.FC = () => {
  const [provider, setProvider] = useState<Provider>('ollama');
  const [baseUrl, setBaseUrl] = useState(DEFAULT_URL.ollama);
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [selectedModel, setSelectedModel] = useState('');
  const [busy, setBusy] = useState(false);
  const [testResult, setTestResult] = useState<any>(null);
  const [message, setMessage] = useState('');

  // The wizard's choices are saved on the server, so they survive a reload and travel in the export bundle (Local AI setup).
  const [urls, setUrls] = useState<Record<Provider, string>>({ ...DEFAULT_URL });
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    api.getLocalAIConfig().then((cfg: any) => {
      const next = { ollama: cfg.ollama_url || DEFAULT_URL.ollama, lmstudio: cfg.lmstudio_url || DEFAULT_URL.lmstudio };
      const p: Provider = cfg.provider === 'lmstudio' ? 'lmstudio' : 'ollama';
      setUrls(next);
      setProvider(p);
      setBaseUrl(next[p]);
      if (cfg.model) setSelectedModel(cfg.model);
    }).catch(() => {}).finally(() => setLoaded(true));
  }, []);

  useEffect(() => {
    if (!loaded) return;
    const t = window.setTimeout(() => {
      api.saveLocalAIConfig({ provider, ollama_url: provider === 'ollama' ? baseUrl : urls.ollama, lmstudio_url: provider === 'lmstudio' ? baseUrl : urls.lmstudio, model: selectedModel }).catch(() => {});
    }, 600);
    return () => window.clearTimeout(t);
  }, [loaded, provider, baseUrl, selectedModel]);   // eslint-disable-line react-hooks/exhaustive-deps

  const chooseProvider = (value: Provider) => {
    setUrls((u) => ({ ...u, [provider]: baseUrl }));
    setProvider(value);
    setBaseUrl(urls[value] || DEFAULT_URL[value]);
    setDiagnostics(null);
    setSelectedModel('');
    setTestResult(null);
    setMessage('');
  };

  const scan = async () => {
    setBusy(true); setMessage(''); setTestResult(null);
    try {
      const result = await api.getLocalAIDiagnostics(provider, baseUrl);
      setDiagnostics(result);
      if (result.models.length && !result.models.some((m: any) => m.id === selectedModel)) {
        setSelectedModel(result.models[0].id);
      }
    } catch (error: any) {
      setMessage(error.message || 'Could not inspect local runtime.');
    } finally { setBusy(false); }
  };

  const test = async () => {
    setBusy(true); setTestResult(null);
    try {
      const apiBase = provider === 'ollama'
        ? `${baseUrl.replace(/\/v1\/?$/, '').replace(/\/$/, '')}/v1`
        : (baseUrl.endsWith('/v1') ? baseUrl : `${baseUrl.replace(/\/$/, '')}/v1`);
      const result = await api.testLocalAI({ provider, model: selectedModel, base_url: apiBase });
      setTestResult(result);
    } catch (error: any) { setTestResult({ ok: false, error: error.message }); }
    finally { setBusy(false); }
  };

  const connect = async () => {
    if (!selectedModel) return;
    setBusy(true); setMessage('');
    try {
      const apiBase = provider === 'ollama'
        ? `${baseUrl.replace(/\/v1\/?$/, '').replace(/\/$/, '')}/v1`
        : (baseUrl.endsWith('/v1') ? baseUrl : `${baseUrl.replace(/\/$/, '')}/v1`);
      const result = await api.createFallbackAccount({
        provider_name: provider,
        label: `${provider === 'ollama' ? 'Ollama' : 'LM Studio'} — ${selectedModel}`,
        base_url: apiBase,
        default_model: selectedModel,
        enabled: true,
      });
      if (result.verified === false) {
        setMessage(`Saved, but the provider verification failed: ${result.verification_error || 'unknown error'}`);
      } else {
        setMessage('Local model added to the global provider queue.');
      }
    } catch (error: any) { setMessage(error.message || 'Could not add local model.'); }
    finally { setBusy(false); }
  };

  return <section className="space-y-6">
    <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
      <div className="flex items-center gap-3">
        <div className="rounded-xl bg-indigo-500/15 p-3"><Server className="h-5 w-5 text-indigo-300" /></div>
        <div>
          <h2 className="text-lg font-semibold">Local AI setup wizard</h2>
          <p className="text-sm text-slate-400">Detect the runtime, list installed models, and run a real inference check before connecting.</p>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {(['ollama', 'lmstudio'] as Provider[]).map((item) =>
          <button key={item} onClick={() => chooseProvider(item)}
            className={`rounded-xl px-4 py-2 text-sm font-medium ${provider === item ? 'bg-indigo-600 text-white' : 'bg-slate-900 text-slate-300 hover:bg-slate-800'}`}>
            {item === 'ollama' ? 'Ollama' : 'LM Studio'}
          </button>)}
      </div>
      <div>
        <label className="mb-1 block text-sm text-slate-300">Local server URL</label>
        <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)}
          className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white" />
        <p className="mt-1 text-xs text-slate-500">Default: {DEFAULT_URL[provider]}. Relay checks this URL from the backend host.</p>
      </div>
      <button onClick={scan} disabled={busy || !baseUrl.trim()}
        className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
        {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />} Scan environment
      </button>
      {diagnostics && <div className="space-y-3 border-t border-slate-800 pt-4">
        <h3 className="font-semibold">Step 1 — Environment checks</h3>
        {diagnostics.checks.map((check) => <div key={check.id} className="flex gap-3 rounded-lg bg-slate-900 p-3">
          {check.ok ? <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-400" /> : <Circle className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />}
          <div><div className="text-sm font-medium">{check.label}</div><div className="text-xs text-slate-400">{check.detail}</div></div>
        </div>)}
        <p className="text-xs text-slate-500">{diagnostics.note}</p>
        <div className="space-y-2">
          <h3 className="font-semibold">Step 2 — Installed models ({diagnostics.models.length})</h3>
          {diagnostics.models.length ? <>
            <select value={selectedModel} onChange={(e) => { setSelectedModel(e.target.value); setTestResult(null); }}
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white">
              {diagnostics.models.map((model) => <option key={model.id} value={model.id}>{model.id}</option>)}
            </select>
            <button onClick={test} disabled={busy || !selectedModel} className="inline-flex items-center gap-2 rounded-xl bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50">
              <Zap className="h-4 w-4" /> Step 3 — Test model inference
            </button>
          </> : <p className="text-sm text-amber-300">No models detected. Install or load a model, then scan again.</p>}
        </div>
        {testResult && <div className={`rounded-lg border p-3 text-sm ${testResult.ok ? 'border-emerald-700 bg-emerald-950/30 text-emerald-200' : 'border-red-700 bg-red-950/30 text-red-200'}`}>
          <strong>{testResult.ok ? 'Inference test passed' : 'Inference test failed'}</strong>
          <p className="mt-1">{testResult.reply || testResult.error || testResult.note}</p>
          {testResult.advice && <p className={`mt-2 text-xs ${testResult.agent_ready ? 'text-emerald-300' : 'text-amber-300'}`}>
            <strong>{testResult.agent_ready ? 'Agent-ready' : 'Not agent-ready'}</strong> (tool calling: {testResult.tool_calling}). {testResult.advice}
          </p>}
        </div>}
        {testResult?.ok && <button onClick={connect} disabled={busy} className="rounded-xl bg-emerald-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
          Step 4 — Add model to Relay provider queue
        </button>}
      </div>}
      {message && <p className="text-sm text-slate-300">{message}</p>}
    </div>
    <Cad3DModelPresets
      provider={provider}
      baseUrl={baseUrl}
      installed={(diagnostics?.models || []).map((m) => m.id)}
      onPulled={(model) => { setSelectedModel(model); setTestResult(null); scan(); }}
    />
    <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-3">
      <h3 className="font-semibold">Manual installation guide</h3>
      <ol className="list-decimal space-y-2 pl-5 text-sm text-slate-300">
        <li>Install <a className="text-indigo-300 underline" href="https://ollama.com/download" target="_blank" rel="noreferrer">Ollama</a> or <a className="text-indigo-300 underline" href="https://lmstudio.ai/" target="_blank" rel="noreferrer">LM Studio</a> on the machine that will host the model.</li>
        <li>Start the runtime. Ollama normally serves at <code>http://localhost:11434</code>; LM Studio's local server normally serves at <code>http://localhost:1234/v1</code>.</li>
        <li>Install/download a chat-capable model. For Ollama, run <code>ollama pull qwen2.5-coder:7b</code>, then ensure <code>ollama serve</code> is running. In LM Studio, download a model and load it, then start the Local Server.</li>
        <li>Use <strong>Scan environment</strong>. Resolve any failed CLI/API/model checks, then scan again.</li>
        <li>Select a model and run the inference test. Only after it passes can you add it to Relay's global provider queue.</li>
      </ol>
      <p className="text-xs text-slate-500">Important: if Relay runs in Docker, WSL, or on another computer, localhost points to that environment. Configure a reachable host URL (and expose the model server securely) instead of assuming it points to your desktop. Do not expose an unauthenticated local model API to the public internet.</p>
    </div>
  </section>;
};

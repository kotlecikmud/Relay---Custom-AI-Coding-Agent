import React, { useEffect, useState } from 'react';
import { CheckCircle2, Circle, Loader2, RefreshCw, Save, Zap } from 'lucide-react';
import { api } from '../services/api';

type Check = { id: string; label: string; ok: boolean; detail: string };
type Diagnostics = { ready: boolean; checks: Check[] };

const inputCls = 'w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white';

export const ReaSettings: React.FC = () => {
  const [cfg, setCfg] = useState<any>(null);
  const [diag, setDiag] = useState<Diagnostics | null>(null);
  const [tools, setTools] = useState<string[]>([]);
  const [busy, setBusy] = useState<'' | 'save' | 'check' | 'test'>('');
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const check = async () => {
    setBusy('check');
    try {
      setDiag(await api.getReaDiagnostics());
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Could not run the checks' });
    } finally {
      setBusy('');
    }
  };

  useEffect(() => {
    api.getReaConfig().then((c: any) => {
      setCfg(c);
      check();
    }).catch((e: any) => setMessage({ ok: false, text: e?.message || 'Could not load REA settings' }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!cfg) return <div className="text-slate-400 text-sm">{message?.text || 'Loading…'}</div>;

  const set = (patch: Record<string, any>) => setCfg((c: any) => ({ ...c, ...patch }));

  const save = async () => {
    setBusy('save');
    setMessage(null);
    try {
      const saved = await api.saveReaConfig({
        enabled: cfg.enabled,
        command: cfg.command,
        args: cfg.args,
        call_timeout_seconds: Number(cfg.call_timeout_seconds) || 600,
      });
      setCfg((c: any) => ({ ...c, ...saved }));
      setMessage({ ok: true, text: 'Saved.' });
      await check();
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Could not save' });
    } finally {
      setBusy('');
    }
  };

  const test = async () => {
    setBusy('test');
    setMessage(null);
    setTools([]);
    try {
      const res = await api.testRea();
      if (res.diagnostics) setDiag(res.diagnostics);
      if (res.ok) {
        setTools(res.tools || []);
        setMessage({ ok: true, text: `REA ${res.server?.version || ''} started: ${res.tool_count} tools available to the agent.` });
      } else {
        setMessage({ ok: false, text: res.error || 'REA did not start.' });
      }
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Test failed' });
    } finally {
      setBusy('');
    }
  };

  return (
    <div className="space-y-6">
      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
        <div>
          <h3 className="font-semibold">REA integration (Reverse Engineer Anything)</h3>
          <p className="text-sm text-slate-400 mt-1">
            Connects the agent to the REA MCP server (github.com/morluto/rea): native binaries, Electron / JavaScript apps, .NET, firmware,
            Android and recorded traffic. REA's 250+ tools are reached through two agent tools, <code className="text-indigo-300">rea_tools</code>{' '}
            (find / describe) and <code className="text-indigo-300">rea_call</code>, so they cost almost no context. Native decompilation needs
            Hopper, Ghidra, IDA or Kuna installed; JavaScript and .NET analysis needs none. REA runs on the machine that hosts the Relay backend.
          </p>
        </div>

        <label className="flex items-center gap-2 text-sm text-slate-200">
          <input type="checkbox" checked={!!cfg.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Enable REA tools for the agent
        </label>

        <div className="grid gap-3 sm:grid-cols-[10rem_1fr]">
          <div>
            <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">Command</label>
            <input className={inputCls} value={cfg.command || ''} onChange={(e) => set({ command: e.target.value })} />
          </div>
          <div>
            <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">Arguments</label>
            <input className={inputCls} value={cfg.args || ''} onChange={(e) => set({ args: e.target.value })} />
          </div>
        </div>
        <p className="text-xs text-slate-500">
          Default: <code>{cfg.default_args}</code>. The version is pinned on purpose; change it here to update REA.
          {cfg.command_line && <> Runs: <code className="break-all">{cfg.command_line}</code></>}
        </p>

        <details className="text-sm">
          <summary className="cursor-pointer text-slate-400">Advanced</summary>
          <div className="mt-3">
            <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">Timeout per REA call (seconds)</label>
            <input className={inputCls} type="number" min={30} value={cfg.call_timeout_seconds} onChange={(e) => set({ call_timeout_seconds: e.target.value })} />
          </div>
        </details>

        <div className="flex flex-wrap gap-2">
          <button onClick={save} disabled={!!busy} className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
            {busy === 'save' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />} Save
          </button>
          <button onClick={check} disabled={!!busy} className="inline-flex items-center gap-2 rounded-xl bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50">
            {busy === 'check' ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />} Check environment
          </button>
          <button onClick={test} disabled={!!busy || !diag?.ready} className="inline-flex items-center gap-2 rounded-xl bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50">
            {busy === 'test' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Zap className="h-4 w-4" />} Start REA &amp; test
          </button>
        </div>
        {busy === 'test' && <p className="text-xs text-slate-400">The first start downloads the REA package with npx, which can take a minute…</p>}

        {message && (
          <div className={`rounded-lg border p-3 text-sm ${message.ok ? 'border-emerald-700 bg-emerald-950/30 text-emerald-200' : 'border-red-700 bg-red-950/30 text-red-200'}`}>
            {message.text}
          </div>
        )}
        {tools.length > 0 && (
          <details className="text-xs text-slate-400">
            <summary className="cursor-pointer">Show the {tools.length} tools</summary>
            <p className="mt-2 break-words font-mono">{tools.join(', ')}</p>
          </details>
        )}
      </div>

      {diag && (
        <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-3">
          <h3 className="font-semibold">
            Environment {diag.ready ? <span className="text-emerald-400 text-sm font-normal">— ready</span> : <span className="text-amber-300 text-sm font-normal">— needs attention</span>}
          </h3>
          <ul className="space-y-2">
            {diag.checks.map((c) => (
              <li key={c.id} className="flex items-start gap-2 text-sm">
                {c.ok ? <CheckCircle2 className="h-4 w-4 text-emerald-400 mt-0.5 shrink-0" /> : <Circle className="h-4 w-4 text-red-400 mt-0.5 shrink-0" />}
                <div>
                  <div className="text-slate-200">{c.label}</div>
                  <div className={`text-xs break-all ${c.ok ? 'text-slate-500' : 'text-amber-300'}`}>{c.detail}</div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-2 text-sm text-slate-300">
        <h3 className="font-semibold">Setup</h3>
        <ol className="list-decimal pl-5 space-y-1">
          <li>Install <strong>Node.js 22.23+</strong> (it includes <code className="text-indigo-300">npx</code>).</li>
          <li>Optional, for native binaries: install Hopper, Ghidra, IDA or Kuna (REA finds them; see its installation guide).</li>
          <li>Tick “Enable”, save, then press “Start REA &amp; test”.</li>
        </ol>
        <p className="text-xs text-slate-500">
          In Supervised mode Relay asks before any REA call that executes or instruments a target, drives a debugger or device, edits the analysis
          database, or reads a path outside the project workspace.
        </p>
      </div>
    </div>
  );
};

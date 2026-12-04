import React, { useEffect, useState } from 'react';
import { CheckCircle2, Circle, Loader2, RefreshCw, Save, Zap } from 'lucide-react';
import { api } from '../services/api';

type Check = { id: string; label: string; ok: boolean; detail: string };
type Diagnostics = { ready: boolean; checks: Check[]; ghidra_version?: string | null; install_dir?: string | null; note?: string };

const inputCls = 'w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white';

export const GhidraSettings: React.FC = () => {
  const [cfg, setCfg] = useState<any>(null);
  const [diag, setDiag] = useState<Diagnostics | null>(null);
  const [busy, setBusy] = useState<'' | 'save' | 'check' | 'test'>('');
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const check = async () => {
    setBusy('check');
    try {
      setDiag(await api.getGhidraDiagnostics());
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Could not run the checks' });
    } finally {
      setBusy('');
    }
  };

  useEffect(() => {
    api.getGhidraConfig().then((c: any) => {
      setCfg(c);
      check();
    }).catch((e: any) => setMessage({ ok: false, text: e?.message || 'Could not load Ghidra settings' }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!cfg) return <div className="text-slate-400 text-sm">{message?.text || 'Loading…'}</div>;

  const set = (patch: Record<string, any>) => setCfg((c: any) => ({ ...c, ...patch }));

  const save = async () => {
    setBusy('save');
    setMessage(null);
    try {
      const saved = await api.saveGhidraConfig({
        enabled: cfg.enabled,
        install_dir: cfg.install_dir,
        java_home: cfg.java_home,
        python: cfg.python,
        max_heap_mb: Number(cfg.max_heap_mb) || 2048,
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
    try {
      const res = await api.testGhidra();
      if (res.diagnostics) setDiag(res.diagnostics);
      setMessage(
        res.ok
          ? { ok: true, text: `Ghidra started successfully (${res.worker?.ghidra_version || 'version unknown'}).` }
          : { ok: false, text: res.error || 'Ghidra did not start.' }
      );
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
          <h3 className="font-semibold">Ghidra integration</h3>
          <p className="text-sm text-slate-400 mt-1">
            Gives the agent 23 tools to import and analyze binaries, decompile, follow cross-references, rename and annotate, and run any
            Ghidra script. Advanced mode uses it (optionally) to analyse binaries. Ghidra runs on the machine that hosts the Relay backend.
          </p>
        </div>

        <label className="flex items-center gap-2 text-sm text-slate-200">
          <input type="checkbox" checked={!!cfg.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Enable Ghidra tools for the agent
        </label>

        <div>
          <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">Ghidra install folder</label>
          <input
            className={inputCls}
            value={cfg.install_dir || ''}
            placeholder={cfg.detected_install_dir || 'C:\\tools\\ghidra_12.1.3_PUBLIC  (the folder containing ghidraRun.bat)'}
            onChange={(e) => set({ install_dir: e.target.value })}
          />
          {cfg.detected_install_dir && !cfg.install_dir && (
            <button className="text-xs text-indigo-300 mt-1 hover:underline" onClick={() => set({ install_dir: cfg.detected_install_dir })}>
              Use detected: {cfg.detected_install_dir}
            </button>
          )}
        </div>

        <details className="text-sm">
          <summary className="cursor-pointer text-slate-400">Advanced</summary>
          <div className="space-y-3 mt-3">
            <div>
              <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">JDK folder (optional)</label>
              <input className={inputCls} value={cfg.java_home || ''} placeholder="Uses JAVA_HOME / PATH when empty" onChange={(e) => set({ java_home: e.target.value })} />
            </div>
            <div>
              <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">Python with pyghidra (optional)</label>
              <input className={inputCls} value={cfg.python || ''} placeholder={cfg.effective_python} onChange={(e) => set({ python: e.target.value })} />
            </div>
            <div>
              <label className="text-xs uppercase font-semibold text-slate-500 block mb-1">Java heap for Ghidra (MB)</label>
              <input className={inputCls} type="number" min={512} value={cfg.max_heap_mb} onChange={(e) => set({ max_heap_mb: e.target.value })} />
              <p className="text-xs text-slate-500 mt-1">Large DLLs/drivers analyze better with 4096 or more.</p>
            </div>
            <p className="text-xs text-slate-500">Ghidra projects are stored in {cfg.effective_projects_dir}</p>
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
            {busy === 'test' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Zap className="h-4 w-4" />} Start Ghidra &amp; test
          </button>
        </div>
        {busy === 'test' && <p className="text-xs text-slate-400">Starting the JVM and Ghidra takes 20–30 seconds the first time…</p>}

        {message && (
          <div className={`rounded-lg border p-3 text-sm ${message.ok ? 'border-emerald-700 bg-emerald-950/30 text-emerald-200' : 'border-red-700 bg-red-950/30 text-red-200'}`}>
            {message.text}
          </div>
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
          <li>Download Ghidra from github.com/NationalSecurityAgency/ghidra/releases and unzip it.</li>
          <li>Install a <strong>full JDK 21 or newer</strong> (a JRE is not enough).</li>
          <li>In the Relay environment run <code className="text-indigo-300">pip install -r requirements-ghidra.txt</code> (PyGhidra).</li>
          <li>Enter the Ghidra folder above, save, then press “Start Ghidra &amp; test”.</li>
        </ol>
      </div>
    </div>
  );
};

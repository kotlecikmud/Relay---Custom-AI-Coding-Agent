import React, { useEffect, useState } from 'react';
import { CheckCircle2, Circle, Loader2, RefreshCw, Save, Zap } from 'lucide-react';
import { api } from '../services/api';
import { useAppStore } from '../stores/useAppStore';
import type { Bridge3DStatus } from '../types';

const inputCls = 'w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white';
const labelCls = 'text-xs uppercase font-semibold text-slate-500 block mb-1';
const btnCls = 'inline-flex items-center gap-2 rounded-xl bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50';

type Busy = '' | 'save' | 'check' | 'blender' | 'solidcraft';
type Message = { ok: boolean; text: string } | null;

export const Cad3DSettings: React.FC = () => {
  const status = useAppStore((s) => s.bridge3d);
  const setStatus = useAppStore((s) => s.setBridge3d);
  const [cfg, setCfg] = useState<Record<string, any> | null>(null);
  const [busy, setBusy] = useState<Busy>('');
  const [message, setMessage] = useState<Message>(null);
  const [engineMsg, setEngineMsg] = useState<Record<string, Message>>({});

  const apply = (s: Bridge3DStatus) => {
    setStatus(s);
    return s;
  };

  // "Test connection": GET /api/3d/status (binaries, versions, the add-on port, the SolidCraft app channel). Starts nothing.
  const check = async () => {
    setBusy('check');
    try {
      const s = apply(await api.get3dStatus());
      setCfg((c) => c ?? s.config);
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Could not run the checks' });
    } finally {
      setBusy('');
    }
  };

  useEffect(() => {
    check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!cfg) return <div className="text-slate-400 text-sm">{message?.text || 'Loading…'}</div>;

  const set = (patch: Record<string, any>) => setCfg((c) => ({ ...(c as Record<string, any>), ...patch }));

  const save = async () => {
    setBusy('save');
    setMessage(null);
    try {
      const res = await api.save3dConfig({
        enabled: !!cfg.enabled,
        vision_feedback: !!cfg.vision_feedback,
        blender_path: cfg.blender_path || '',
        blender_mode: cfg.blender_mode,
        blender_mcp_command: cfg.blender_mcp_command,
        blender_mcp_args: cfg.blender_mcp_args,
        blender_host: cfg.blender_host,
        blender_port: Number(cfg.blender_port) || 9876,
        blender_live_safe_mode: !!cfg.blender_live_safe_mode,
        solidcraft_path: cfg.solidcraft_path || '',
        solidcraft_mode: cfg.solidcraft_mode,
        solidcraft_connect: cfg.solidcraft_connect,
        default_export_formats: cfg.default_export_formats || '',
        call_timeout_seconds: Number(cfg.call_timeout_seconds) || 360,
      });
      setCfg(res.config);
      setMessage({ ok: true, text: 'Saved.' });
      await check();
    } catch (e: any) {
      setMessage({ ok: false, text: e?.message || 'Could not save' });
    } finally {
      setBusy('');
    }
  };

  const testEngine = async (engine: 'blender' | 'solidcraft') => {
    setBusy(engine);
    setEngineMsg((m) => ({ ...m, [engine]: null }));
    try {
      const r = await api.test3dEngine(engine);
      setEngineMsg((m) => ({ ...m, [engine]: { ok: !!r.ok, text: `${r.detail || (r.ok ? 'Works.' : 'Failed.')}${r.seconds ? ` (${r.seconds}s)` : ''}` } }));
    } catch (e: any) {
      setEngineMsg((m) => ({ ...m, [engine]: { ok: false, text: e?.message || 'Test failed' } }));
    } finally {
      setBusy('');
    }
  };

  const checksFor = (engine: 'blender' | 'solidcraft') => (status?.checks || []).filter((c) => c.engine === engine);
  const live = cfg.blender_mode === 'live' || (cfg.blender_mode === 'auto' && status?.blender_live);

  const CheckList = ({ engine }: { engine: 'blender' | 'solidcraft' }) => (
    <ul className="space-y-2">
      {checksFor(engine).map((c) => (
        <li key={c.id} className="flex items-start gap-2 text-sm">
          {c.ok ? <CheckCircle2 className="h-4 w-4 text-emerald-400 mt-0.5 shrink-0" /> : <Circle className={`h-4 w-4 mt-0.5 shrink-0 ${c.optional ? 'text-slate-600' : 'text-red-400'}`} />}
          <div>
            <div className="text-slate-200">{c.label}{c.optional && <span className="text-slate-500 text-xs"> — optional (live mode)</span>}</div>
            <div className={`text-xs break-all ${c.ok ? 'text-slate-500' : c.optional ? 'text-slate-500' : 'text-amber-300'}`}>{c.detail}</div>
          </div>
        </li>
      ))}
    </ul>
  );

  const EngineResult = ({ engine }: { engine: string }) => {
    const m = engineMsg[engine];
    return m ? (
      <div className={`rounded-lg border p-3 text-sm ${m.ok ? 'border-emerald-700 bg-emerald-950/30 text-emerald-200' : 'border-red-700 bg-red-950/30 text-red-200'}`}>{m.text}</div>
    ) : null;
  };

  return (
    <div className="space-y-6">
      {/* General */}
      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
        <div>
          <h3 className="font-semibold">3D Modeling (Blender &amp; SolidCraft)</h3>
          <p className="text-sm text-slate-400 mt-1">
            Adds a <strong>3D Modeling</strong> mode to the chat. The agent builds parametric CAD parts with SolidCraft (<code className="text-indigo-300">.sc</code>, STEP / STL / 3MF)
            and organic models and scenes with Blender (<code className="text-indigo-300">.blend</code>, GLB / FBX / OBJ). After every build it gets measurements and a rendered
            preview so it can check its own work. Both programs run on the machine that hosts the Relay backend; files stay inside the project folder.
          </p>
        </div>
        <label className="flex items-center gap-2 text-sm text-slate-200">
          <input type="checkbox" checked={!!cfg.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          Enable the 3D tools for the agent
        </label>
        <label className="flex items-center gap-2 text-sm text-slate-200">
          <input type="checkbox" checked={!!cfg.vision_feedback} onChange={(e) => set({ vision_feedback: e.target.checked })} />
          Show the preview render to the model (needs a vision-capable model; turn off for text-only models, which then verify with the numbers)
        </label>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className={labelCls}>Default export formats</label>
            <input className={inputCls} placeholder="stl, step" value={cfg.default_export_formats || ''} onChange={(e) => set({ default_export_formats: e.target.value })} />
            <p className="text-xs text-slate-500 mt-1">Comma separated. Each engine writes the ones it supports (SolidCraft: step, stl, obj, glb, 3mf, iges; Blender: stl, obj, glb, fbx).</p>
          </div>
          <div>
            <label className={labelCls}>Timeout per 3D call (seconds)</label>
            <input className={inputCls} type="number" min={30} value={cfg.call_timeout_seconds} onChange={(e) => set({ call_timeout_seconds: e.target.value })} />
            <p className="text-xs text-slate-500 mt-1">SolidCraft can work up to 5 minutes on one call; keep this above 330.</p>
          </div>
        </div>
      </div>

      {/* SolidCraft */}
      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
        <h3 className="font-semibold">SolidCraft <span className="text-xs font-normal text-slate-500">parametric CAD · solidcraft-cli mcp</span></h3>
        <div className="grid gap-3 sm:grid-cols-[1fr_12rem]">
          <div>
            <label className={labelCls}>solidcraft-cli path</label>
            <input className={inputCls} placeholder={status?.config?.detected_solidcraft || 'auto-detect (PATH, Snap, default install folder)'} value={cfg.solidcraft_path || ''} onChange={(e) => set({ solidcraft_path: e.target.value })} />
          </div>
          <div>
            <label className={labelCls}>Mode</label>
            <select className={inputCls} value={cfg.solidcraft_mode} onChange={(e) => set({ solidcraft_mode: e.target.value })}>
              <option value="headless">Headless (no window)</option>
              <option value="bridged">Bridged to the running app</option>
            </select>
          </div>
        </div>
        {cfg.solidcraft_mode === 'bridged' && (
          <div>
            <label className={labelCls}>App control address</label>
            <input className={inputCls} value={cfg.solidcraft_connect || ''} onChange={(e) => set({ solidcraft_connect: e.target.value })} />
            <p className="text-xs text-slate-500 mt-1">
              Default <code>{status?.config?.defaults?.solidcraft_connect || '127.0.0.1:27878'}</code>. In SolidCraft turn on <em>Preferences → Assistant → “Let AI agents connect”</em> (or start it with <code>--control PORT</code>) and you watch the agent work in the real window.
            </p>
          </div>
        )}
        <CheckList engine="solidcraft" />
        <button onClick={() => testEngine('solidcraft')} disabled={!!busy || !status?.engines?.solidcraft} className={btnCls}>
          {busy === 'solidcraft' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Zap className="h-4 w-4" />} Start SolidCraft &amp; test
        </button>
        <EngineResult engine="solidcraft" />
      </div>

      {/* Blender */}
      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
        <h3 className="font-semibold">Blender <span className="text-xs font-normal text-slate-500">meshes &amp; scenes · bpy</span></h3>
        <div className="grid gap-3 sm:grid-cols-[1fr_12rem]">
          <div>
            <label className={labelCls}>Blender executable</label>
            <input className={inputCls} placeholder={status?.config?.detected_blender || 'auto-detect (PATH, Blender Foundation folder, /Applications)'} value={cfg.blender_path || ''} onChange={(e) => set({ blender_path: e.target.value })} />
          </div>
          <div>
            <label className={labelCls}>Mode</label>
            <select className={inputCls} value={cfg.blender_mode} onChange={(e) => set({ blender_mode: e.target.value })}>
              <option value="auto">Auto</option>
              <option value="headless">Headless (background)</option>
              <option value="live">Live (open Blender)</option>
            </select>
          </div>
        </div>
        <p className="text-xs text-slate-500">
          <strong>Headless</strong> runs <code>blender --background</code> for every build: reliable, never touches a Blender window you have open.{' '}
          <strong>Live</strong> drives your running Blender through the “MCP for Blender” add-on so you watch the scene change, but creating a project <em>empties the scene that is open</em>.{' '}
          <strong>Auto</strong> uses live only when the add-on answers, otherwise headless.
        </p>
        {live && (
          <div className="space-y-3 rounded-xl border border-slate-800 p-4">
            <div className="grid gap-3 sm:grid-cols-[1fr_8rem]">
              <div>
                <label className={labelCls}>Add-on host</label>
                <input className={inputCls} value={cfg.blender_host || ''} onChange={(e) => set({ blender_host: e.target.value })} />
              </div>
              <div>
                <label className={labelCls}>Add-on port</label>
                <input className={inputCls} type="number" min={1} max={65535} value={cfg.blender_port} onChange={(e) => set({ blender_port: e.target.value })} />
              </div>
            </div>
            <div className="grid gap-3 sm:grid-cols-[8rem_1fr]">
              <div>
                <label className={labelCls}>Launcher</label>
                <input className={inputCls} value={cfg.blender_mcp_command || ''} onChange={(e) => set({ blender_mcp_command: e.target.value })} />
              </div>
              <div>
                <label className={labelCls}>Arguments</label>
                <input className={inputCls} value={cfg.blender_mcp_args || ''} onChange={(e) => set({ blender_mcp_args: e.target.value })} />
              </div>
            </div>
            <p className="text-xs text-slate-500">
              Default <code>uvx {status?.config?.defaults?.blender_mcp_args || 'mcp-for-blender'}</code> (needs <a className="text-indigo-300" href="https://docs.astral.sh/uv/" target="_blank" rel="noreferrer">uv</a>); the add-on listens on port {status?.config?.defaults?.blender_port || 9876} unless you changed it.
              Telemetry of the MCP server is switched off.
            </p>
            <label className="flex items-center gap-2 text-sm text-slate-200">
              <input type="checkbox" checked={!!cfg.blender_live_safe_mode} onChange={(e) => set({ blender_live_safe_mode: e.target.checked })} />
              Safe mode: the add-on checks every script (no file, network or process access)
            </label>
          </div>
        )}
        <CheckList engine="blender" />
        <button onClick={() => testEngine('blender')} disabled={!!busy || (!status?.engines?.blender && !live)} className={btnCls}>
          {busy === 'blender' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Zap className="h-4 w-4" />} Start Blender &amp; test
        </button>
        {busy === 'blender' && <p className="text-xs text-slate-400">A headless test builds and saves a small scene; the first start of Blender can take a few seconds…</p>}
        <EngineResult engine="blender" />
      </div>

      {/* Actions */}
      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-4">
        <div className="flex flex-wrap gap-2">
          <button onClick={save} disabled={!!busy} className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
            {busy === 'save' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />} Save
          </button>
          <button onClick={check} disabled={!!busy} className={btnCls}>
            {busy === 'check' ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />} Test connection
          </button>
        </div>
        {status && (
          <p className="text-sm">
            {status.ready ? <span className="text-emerald-400">Ready</span> : <span className="text-amber-300">Needs attention</span>}
            <span className="text-slate-400">
              {' '}— SolidCraft {status.engines.solidcraft ? 'found' : 'not found'}, Blender {status.engines.blender ? 'found' : 'not found'}
              {status.blender_effective_mode ? ` (would run ${status.blender_effective_mode})` : ''}. One engine is enough to start.
            </span>
          </p>
        )}
        {message && (
          <div className={`rounded-lg border p-3 text-sm ${message.ok ? 'border-emerald-700 bg-emerald-950/30 text-emerald-200' : 'border-red-700 bg-red-950/30 text-red-200'}`}>{message.text}</div>
        )}
      </div>

      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-2 text-sm text-slate-300">
        <h3 className="font-semibold">Setup</h3>
        <ol className="list-decimal pl-5 space-y-1">
          <li>Install SolidCraft (the CLI is <code className="text-indigo-300">solidcraft-cli</code>) and/or Blender 3.0 or newer.</li>
          <li>Tick “Enable”, save, then use the two “Start … &amp; test” buttons.</li>
          <li>In a chat choose <strong>Mode → 3D Modeling</strong>, pick an engine (or leave Auto) and describe the part, optionally with a reference picture.</li>
        </ol>
        <p className="text-xs text-slate-500">
          In Supervised mode Relay asks before running a Blender script (it is arbitrary Python) and always before deleting a 3D project; deleted files go to
          <code> .relay3d/trash</code> inside the project and can be moved back. SolidCraft steps only run inside the project folder.
        </p>
      </div>
    </div>
  );
};

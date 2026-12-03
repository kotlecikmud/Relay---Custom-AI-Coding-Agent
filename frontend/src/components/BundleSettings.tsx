import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, CheckCircle2, Download, Loader2, Upload } from 'lucide-react';
import { api, BUNDLE_SECTIONS, type BundleSection } from '../services/api';
import { useAppStore } from '../stores/useAppStore';
import type { Project } from '../types';

const inputCls = 'w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:outline-none focus:border-indigo-500';
const cardCls = 'rounded-2xl border border-slate-800 bg-slate-950 p-5 space-y-4';

const SECTION_META: Record<BundleSection, { label: string; hint: string }> = {
  settings: { label: 'Settings', hint: 'Agent prompt and rules, command permissions, default step limit, workspaces folder.' },
  ghidra_config: { label: 'Ghidra configuration', hint: 'Install folder, JDK, Python, heap size, projects folder.' },
  rea_config: { label: 'REA configuration', hint: 'Launcher, arguments, call timeout.' },
  local_ai_setup: { label: 'Local AI setup', hint: 'Runtime, server URLs, chosen model and the local (Ollama / LM Studio / vLLM) provider entries.' },
  api_keys: { label: 'API keys', hint: 'Hosted-provider keys with their rate-limit delay. Encrypted inside the zip with the passphrase below.' },
  projects: { label: 'Projects', hint: 'Project list and memories. Source files only if you tick the option below.' },
  chats: { label: 'Chats', hint: 'All messages, including attached images and dropped documents.' },
  sessions: { label: 'Sessions', hint: 'Provider / model / mode, step limits, Advanced-mode plans, tasks, tool history, usage.' },
  ghidra_cache: { label: 'Ghidra cache', hint: 'Analysed Ghidra projects, so nothing has to be analysed again. Can be large; tied to the Ghidra version.' },
};
const PROJECT_SECTIONS: BundleSection[] = ['projects', 'chats', 'sessions', 'ghidra_cache'];
const SETTING_SECTIONS: BundleSection[] = ['settings', 'ghidra_config', 'rea_config', 'local_ai_setup'];
const mb = (n: number) => `${(n / 1024 / 1024).toFixed(n > 10 * 1024 * 1024 ? 0 : 1)} MB`;

const Check: React.FC<{ checked: boolean; onChange: (v: boolean) => void; label: React.ReactNode; hint?: string; disabled?: boolean }> = ({
  checked, onChange, label, hint, disabled,
}) => (
  <label className={`flex items-start gap-2.5 text-sm ${disabled ? 'opacity-50' : 'cursor-pointer'}`}>
    <input type="checkbox" className="mt-0.5 accent-indigo-500" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
    <span>
      <span className="text-slate-200">{label}</span>
      {hint && <span className="block text-[11px] text-slate-500">{hint}</span>}
    </span>
  </label>
);

type Msg = { ok: boolean; text: string } | null;

const ExportCard: React.FC = () => {
  const [projects, setProjects] = useState<Project[]>([]);
  const [overview, setOverview] = useState<any | null>(null);
  const [chosen, setChosen] = useState<Set<BundleSection>>(new Set(BUNDLE_SECTIONS.filter((x) => x !== 'ghidra_cache')));
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [files, setFiles] = useState(false);
  const [git, setGit] = useState(false);
  const [pass, setPass] = useState('');
  const [pass2, setPass2] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg>(null);

  useEffect(() => {
    api.getProjects().then((list: Project[]) => {
      setProjects(list || []);
      setSelected(new Set((list || []).map((p) => p.id)));
    }).catch(() => {});
    api.getBundleOverview().then(setOverview).catch(() => {});
  }, []);

  const toggle = (id: BundleSection, v: boolean) => setChosen((c) => { const n = new Set(c); if (v) n.add(id); else n.delete(id); return n; });
  const has = (id: BundleSection) => chosen.has(id);
  const withProjects = PROJECT_SECTIONS.some(has);
  const needPass = has('api_keys') || has('local_ai_setup');
  const passRequired = has('api_keys');
  const passOk = !needPass || (pass === pass2 && (pass.length >= 8 || (!passRequired && pass.length === 0)));
  const count = (id: BundleSection): string => {
    const c = overview?.counts;
    if (!c) return '';
    if (id === 'api_keys') return ` (${c.api_keys})`;
    if (id === 'local_ai_setup') return ` (${c.local_ai_setup} settings, ${c.local_ai_accounts} provider entries)`;
    if (id === 'projects') return ` (${c.projects})`;
    if (id === 'chats') return ` (${(overview.projects || []).reduce((n: number, p: any) => n + p.messages, 0)} messages)`;
    if (id === 'sessions') return ` (${(overview.projects || []).reduce((n: number, p: any) => n + p.sessions, 0)})`;
    if (id === 'ghidra_cache') return ` (${mb((overview.projects || []).filter((p: any) => selected.has(p.id)).reduce((n: number, p: any) => n + p.ghidra_cache_bytes, 0))})`;
    return ` (${c[id] ?? 0} values)`;
  };

  const doExport = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const allSelected = selected.size === projects.length;
      const { blob, filename } = await api.exportBundle({
        passphrase: needPass && pass ? pass : undefined,
        sections: BUNDLE_SECTIONS.filter(has),
        project_ids: withProjects && !allSelected ? Array.from(selected) : null,
        include_files: has('projects') && files,
        include_git: has('projects') && files && git,
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      setMsg({ ok: true, text: `Saved ${filename} (${(blob.size / 1024 / 1024).toFixed(1)} MB).` });
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || 'Export failed' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={cardCls}>
      <div>
        <h3 className="text-base font-semibold text-slate-100 flex items-center gap-2"><Download className="w-4 h-4 text-indigo-400" /> Export a bundle</h3>
        <p className="text-xs text-slate-500 mt-1">One .zip with everything configurable, each part optional: import it on another workstation and nothing has to be typed in again.</p>
      </div>

      <div className="space-y-3">
        {BUNDLE_SECTIONS.map((id) => (
          <React.Fragment key={id}>
            <Check checked={has(id)} onChange={(v) => toggle(id, v)} label={`${SECTION_META[id].label}${count(id)}`} hint={SECTION_META[id].hint} />
            {id === 'projects' && has('projects') && (
              <div className="ml-6 space-y-3">
                <Check checked={files} onChange={setFiles} label="Include project files" hint="Working tree without node_modules, venvs and build folders (files over 50 MB are skipped). Can make the zip large. May contain .env files." />
                {files && <Check checked={git} onChange={setGit} label="Include .git history" />}
              </div>
            )}
          </React.Fragment>
        ))}
        {withProjects && projects.length > 0 && (
          <div>
            <p className="text-[11px] text-slate-500 mb-1">Projects included (chats, sessions and the Ghidra cache belong to a project, so it is included automatically):</p>
            <div className="max-h-36 overflow-y-auto rounded-lg border border-slate-800 p-2 space-y-1">
              {projects.map((p) => (
                <Check
                  key={p.id}
                  checked={selected.has(p.id)}
                  onChange={(v) => setSelected((s2) => { const n = new Set(s2); if (v) n.add(p.id); else n.delete(p.id); return n; })}
                  label={<span>{p.name} <span className="text-slate-600 font-mono text-[11px]">{p.path}</span></span>}
                />
              ))}
            </div>
          </div>
        )}
        <div className="flex gap-3 text-[11px]">
          <button type="button" className="text-indigo-300 hover:underline" onClick={() => setChosen(new Set(BUNDLE_SECTIONS))}>Select all</button>
          <button type="button" className="text-indigo-300 hover:underline" onClick={() => setChosen(new Set(SETTING_SECTIONS))}>Settings only</button>
          <button type="button" className="text-slate-400 hover:underline" onClick={() => setChosen(new Set())}>None</button>
        </div>
      </div>

      {needPass && (
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs text-slate-300 mb-1">Passphrase for the keys <span className="text-slate-500">({passRequired ? 'min. 8 characters' : 'only needed if a local entry has a key'})</span></label>
            <input type="password" className={inputCls} value={pass} onChange={(e) => setPass(e.target.value)} autoComplete="new-password" />
          </div>
          <div>
            <label className="block text-xs text-slate-300 mb-1">Repeat passphrase</label>
            <input type="password" className={`${inputCls} ${pass2 && pass !== pass2 ? 'border-red-500/60' : ''}`} value={pass2} onChange={(e) => setPass2(e.target.value)} autoComplete="new-password" />
          </div>
          <p className="col-span-2 text-[11px] text-amber-300/80">There is no way to recover the keys without this passphrase. Keep the zip private anyway.</p>
        </div>
      )}

      <div className="flex items-center gap-3">
        <button
          onClick={doExport}
          disabled={busy || !passOk || chosen.size === 0 || (withProjects && selected.size === 0 && !SETTING_SECTIONS.concat(['api_keys']).some(has))}
          className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
        >
          {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Download className="w-4 h-4" />} {busy ? 'Building zip…' : 'Export bundle'}
        </button>
        {msg && <span className={`text-xs flex items-center gap-1 ${msg.ok ? 'text-emerald-400' : 'text-red-400'}`}>{msg.ok ? <CheckCircle2 className="w-3.5 h-3.5" /> : <AlertCircle className="w-3.5 h-3.5" />} {msg.text}</span>}
      </div>
    </div>
  );
};

interface Inspected {
  created_at?: string;
  sections: Record<BundleSection, { included?: boolean; count?: number; accounts?: number }>;
  keys: { included: boolean; count: number; needs_passphrase: boolean };
  settings: { included?: boolean; count?: number };
  projects: { index: number; name: string; project_type: string; original_path: string; remote_url?: string; sessions: number; has_files: boolean; file_count: number }[];
  warnings: string[];
  passphrase_ok: boolean | null;
}

const ImportCard: React.FC = () => {
  const fileRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [info, setInfo] = useState<Inspected | null>(null);
  const [pass, setPass] = useState('');
  const [chosen, setChosen] = useState<Set<BundleSection>>(new Set());
  const [paths, setPaths] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [roots, setRoots] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState<'' | 'inspect' | 'import'>('');
  const [msg, setMsg] = useState<Msg>(null);
  const [result, setResult] = useState<any | null>(null);

  const inspect = async (f: File, passphrase: string) => {
    setBusy('inspect');
    setMsg(null);
    try {
      const res: Inspected = await api.inspectBundle(f, passphrase);
      setInfo(res);
      setChosen((cur) => (cur.size ? cur : new Set(BUNDLE_SECTIONS.filter((id) => res.sections?.[id]?.included))));
      setSelected((cur) => (cur.size ? cur : new Set(res.projects.map((p) => p.index))));
      if (passphrase && res.keys.needs_passphrase && res.passphrase_ok === false) setMsg({ ok: false, text: 'Wrong passphrase.' });
    } catch (e: any) {
      setInfo(null);
      setMsg({ ok: false, text: e?.message || 'Could not read this file' });
    } finally {
      setBusy('');
    }
  };

  const onPick = (f: File | null) => {
    setFile(f);
    setInfo(null);
    setResult(null);
    setSelected(new Set());
    setChosen(new Set());
    setRoots({});
    if (f) inspect(f, '');
  };

  const has = (id: BundleSection) => chosen.has(id);
  const avail = (id: BundleSection) => !!info?.sections?.[id]?.included;
  const withProjects = PROJECT_SECTIONS.some((id) => has(id) && avail(id));
  const needPass = !!info && (has('api_keys') || has('local_ai_setup')) && info.keys.included && info.keys.needs_passphrase;
  const canImport = !!file && !!info && busy === '' && (!needPass || pass.length > 0) && BUNDLE_SECTIONS.some((id) => has(id) && avail(id));

  const doImport = async () => {
    if (!file || !info) return;
    setBusy('import');
    setMsg(null);
    try {
      const cleanRoots: Record<number, string> = {};
      Object.entries(roots).forEach(([k, v]) => { if (v.trim()) cleanRoots[Number(k)] = v.trim(); });
      const res = await api.importBundle(file, {
        passphrase: pass,
        sections: BUNDLE_SECTIONS.filter((id) => has(id) && avail(id)),
        apply_machine_paths: paths,
        project_indexes: selected.size === info.projects.length ? null : Array.from(selected),
        project_paths: cleanRoots,
      });
      setResult(res);
      api.getProjects().then((list: Project[]) => useAppStore.getState().setProjects(list)).catch(() => {});
      useAppStore.getState().bumpAccounts();
    } catch (e: any) {
      setMsg({ ok: false, text: e?.message || 'Import failed' });
    } finally {
      setBusy('');
    }
  };

  return (
    <div className={cardCls}>
      <div>
        <h3 className="text-base font-semibold text-slate-100 flex items-center gap-2"><Upload className="w-4 h-4 text-indigo-400" /> Import a bundle</h3>
        <p className="text-xs text-slate-500 mt-1">Adds the parts you choose (settings, API keys, chats, sessions, Ghidra cache, ...) from a bundle exported on another workstation. Existing keys and projects are kept; duplicates are skipped.</p>
      </div>

      <div className="flex items-center gap-3">
        <input ref={fileRef} type="file" accept=".zip,application/zip" className="hidden" onChange={(e) => onPick(e.target.files?.[0] ?? null)} />
        <button onClick={() => fileRef.current?.click()} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 hover:bg-slate-900">Choose .zip…</button>
        <span className="text-xs text-slate-400 truncate">{file ? file.name : 'No file chosen'}</span>
        {busy === 'inspect' && <Loader2 className="w-4 h-4 animate-spin text-slate-400" />}
      </div>

      {info && !result && (
        <div className="space-y-4">
          {info.created_at && <p className="text-[11px] text-slate-500">Created {new Date(info.created_at).toLocaleString()}</p>}
          {info.warnings.length > 0 && (
            <ul className="text-[11px] text-amber-300/90 list-disc ml-4 space-y-0.5">{info.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
          )}

          <div className="space-y-3">
            {BUNDLE_SECTIONS.map((id) => {
              const sec = info.sections?.[id];
              const n = sec?.count ?? 0;
              return (
                <React.Fragment key={id}>
                  <Check
                    checked={has(id) && avail(id)}
                    disabled={!avail(id)}
                    onChange={(v) => setChosen((c) => { const nx = new Set(c); if (v) nx.add(id); else nx.delete(id); return nx; })}
                    label={`${SECTION_META[id].label}${avail(id) ? ` (${n}${sec?.accounts ? ` + ${sec.accounts} provider entries` : ''})` : ''}`}
                    hint={avail(id) ? undefined : 'Not in this bundle.'}
                  />
                  {id === 'settings' && SETTING_SECTIONS.some((x) => has(x) && avail(x)) && (
                    <div className="ml-6"><Check checked={paths} onChange={setPaths} label="Also apply folder paths of the other machine" hint="Workspaces folder, Ghidra install / JDK / projects folders. Leave off unless both machines use the same folders." /></div>
                  )}
                </React.Fragment>
              );
            })}
          </div>

          {withProjects && info.projects.length > 0 && (
            <div className="space-y-2">
              {info.projects.map((p) => (
                <div key={p.index} className="rounded-lg border border-slate-800 p-2.5 space-y-1.5">
                  <Check
                    checked={selected.has(p.index)}
                    onChange={(v) => setSelected((s) => { const n = new Set(s); if (v) n.add(p.index); else n.delete(p.index); return n; })}
                    label={<span>{p.name} <span className="text-slate-500 text-[11px]">· {p.sessions} session(s){p.has_files ? ` · ${p.file_count} files` : ' · no files'}</span></span>}
                    hint={p.original_path ? `was: ${p.original_path}` : undefined}
                  />
                  {selected.has(p.index) && (
                    <input
                      className={`${inputCls} text-xs`}
                      placeholder={p.has_files ? 'Folder to restore the files into (default: a new folder in the workspaces directory)' : 'Root folder on this machine (optional - can be set later)'}
                      value={roots[p.index] ?? ''}
                      onChange={(e) => setRoots((r) => ({ ...r, [p.index]: e.target.value }))}
                    />
                  )}
                </div>
              ))}
            </div>
          )}

          {needPass && (
            <div>
              <label className="block text-xs text-slate-300 mb-1">Passphrase of this bundle</label>
              <div className="flex gap-2">
                <input type="password" className={inputCls} value={pass} onChange={(e) => setPass(e.target.value)}
                  onBlur={() => file && pass && inspect(file, pass)} autoComplete="off" />
                {info.passphrase_ok === true && <CheckCircle2 className="w-5 h-5 text-emerald-400 self-center shrink-0" />}
              </div>
            </div>
          )}

          <button onClick={doImport} disabled={!canImport}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-40">
            {busy === 'import' ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />} {busy === 'import' ? 'Importing…' : 'Import'}
          </button>
        </div>
      )}

      {msg && <p className={`text-xs flex items-center gap-1 ${msg.ok ? 'text-emerald-400' : 'text-red-400'}`}>{msg.ok ? <CheckCircle2 className="w-3.5 h-3.5" /> : <AlertCircle className="w-3.5 h-3.5" />} {msg.text}</p>}

      {result && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 text-xs space-y-1.5 text-slate-200">
          <p className="font-semibold text-emerald-300 flex items-center gap-1"><CheckCircle2 className="w-4 h-4" /> Import finished</p>
          {result.accounts && <p>API keys: {result.accounts.added} added ({result.accounts.with_key} with a key), {result.accounts.already_present} already present. Use "Test" on a key to check it.</p>}
          {result.sections && <p className="text-slate-400">Imported: {result.sections.join(', ')}.</p>}
          {result.settings && <p>Settings: {result.settings.applied} applied{result.settings.skipped_machine_specific?.length ? `, ${result.settings.skipped_machine_specific.length} folder setting(s) kept as on this machine` : ''}.</p>}
          {result.projects && result.projects.map((p: any, i: number) => (
            <p key={i}>
              Project <b>{p.name}</b>: {p.status === 'imported' ? 'imported' : 'already present'} → <span className="font-mono text-slate-400">{p.path}</span>
              {p.files_restored ? ` (${p.files_restored} files restored)` : ''}{p.ghidra_files_restored ? ` (${p.ghidra_files_restored} Ghidra cache files restored)` : ''}
              {p.needs_root && <span className="text-amber-300"> — empty placeholder folder: open the project and use “Change root directory” to point it at your code{p.remote_url ? ` (remote: ${p.remote_url})` : ''}.</span>}
            </p>
          ))}
          {result.warnings?.length > 0 && <ul className="list-disc ml-4 text-amber-300/90">{result.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>}
        </div>
      )}
    </div>
  );
};

export const BundleSettings: React.FC = () => (
  <div className="space-y-6">
    <ExportCard />
    <ImportCard />
  </div>
);

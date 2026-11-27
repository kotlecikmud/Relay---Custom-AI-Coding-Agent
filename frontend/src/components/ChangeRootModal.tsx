import React, { useState } from 'react';
import { AlertTriangle, FolderInput, X } from 'lucide-react';
import { api } from '../services/api';
import type { Project } from '../types';

/**
 * Re-point a project at another root directory (also renames it). Nothing is moved or copied: the project simply starts
 * using the folder you enter, so move the files yourself first if you want them to go along.
 */
export const ChangeRootModal: React.FC<{
  project: Project;
  onClose: () => void;
  onChanged: (project: Project) => void;
}> = ({ project, onClose, onChanged }) => {
  const [path, setPath] = useState(project.path);
  const [name, setName] = useState(project.name);
  const [create, setCreate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const unchanged = path.trim() === project.path && name.trim() === project.name;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await api.updateProject(project.id, {
        name: name.trim() !== project.name ? name.trim() : undefined,
        path: path.trim() !== project.path ? path.trim() : undefined,
        create_if_missing: create,
      });
      onChanged(res.project as Project);
    } catch (err: any) {
      // errors look like "400 Directory not found: ..."; show the readable part
      setError(String(err?.message || 'Could not change the project').replace(/^\d{3}\s+/, ''));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-lg p-6 space-y-4 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-slate-800 pb-3">
          <h3 className="text-base font-semibold text-slate-100 flex items-center gap-2">
            <FolderInput className="w-4 h-4 text-indigo-400" /> Project folder
          </h3>
          <button onClick={onClose} className="text-slate-400 hover:text-white"><X className="w-4 h-4" /></button>
        </div>

        <form onSubmit={submit} className="space-y-3 text-xs">
          <div>
            <label className="block text-slate-300 font-medium mb-1">Project name</label>
            <input value={name} onChange={(e) => setName(e.target.value)} required
              className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500" />
          </div>
          <div>
            <label className="block text-slate-300 font-medium mb-1">Root directory</label>
            <input value={path} onChange={(e) => setPath(e.target.value)} required spellCheck={false}
              placeholder="Absolute path, e.g. C:\code\my-app or /home/me/my-app"
              className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500" />
            <p className="text-[11px] text-slate-500 mt-1">Currently: <span className="font-mono">{project.path}</span></p>
          </div>
          <label className="flex items-center gap-2 text-slate-400 cursor-pointer select-none">
            <input type="checkbox" checked={create} onChange={(e) => setCreate(e.target.checked)} className="accent-indigo-500" />
            Create the folder if it does not exist
          </label>

          {path.trim() !== project.path && (
            <div className="flex gap-2 rounded-xl border border-amber-500/30 bg-amber-500/5 p-2.5 text-[11px] text-amber-200/90">
              <AlertTriangle className="w-4 h-4 shrink-0 text-amber-400" />
              <span>
                Files are <b>not</b> moved or copied; the project just starts using this folder (its chats and memory stay). Open files are closed,
                the code index is rebuilt, and a running task has to be stopped first.
              </span>
            </div>
          )}
          {error && <p className="text-red-400 text-xs break-words">{error}</p>}

          <div className="flex justify-end gap-3 pt-2">
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl text-slate-400 hover:text-white hover:bg-slate-900">Cancel</button>
            <button type="submit" disabled={busy || unchanged || !path.trim() || !name.trim()}
              className="bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white px-4 py-2 rounded-xl font-medium">
              {busy ? 'Saving…' : 'Save'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};

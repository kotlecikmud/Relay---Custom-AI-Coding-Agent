import React, { useCallback, useEffect, useMemo, useRef } from 'react';
import Editor, { DiffEditor } from '@monaco-editor/react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import { X, Save, GitCompare, Code, Sparkles } from 'lucide-react';
import type { OpenFile, ViewMode } from '../types';
import { hashText, languageFor, lineDiffStats, normalizeEol } from '../utils/diffStats';
import type { DiffStats } from '../utils/diffStats';

type DiffOptions = NonNullable<React.ComponentProps<typeof DiffEditor>['options']>;
type EditorOptions = NonNullable<React.ComponentProps<typeof Editor>['options']>;

const FONT = 'JetBrains Mono, Fira Code, Consolas, monospace';

const DIFF_BASE_OPTIONS = {
  readOnly: true,
  originalEditable: false,
  minimap: { enabled: false },
  fontSize: 13,
  fontFamily: FONT,
  automaticLayout: true,
  scrollBeyondLastLine: false,
  renderOverviewRuler: true,
  ignoreTrimWhitespace: false,
} as const;

// "Full Diff": whole file, old and new next to each other.
const SIDE_BY_SIDE_OPTIONS = { ...DIFF_BASE_OPTIONS, renderSideBySide: true } as unknown as DiffOptions;
// "Modified Parts": one column, unchanged stretches collapsed so only the changes (plus a little context) remain.
const CHANGES_ONLY_OPTIONS = {
  ...DIFF_BASE_OPTIONS,
  renderSideBySide: false,
  hideUnchangedRegions: { enabled: true, contextLineCount: 3, minimumLineCount: 4, revealLineCount: 20 },
} as unknown as DiffOptions;
const EDITOR_OPTIONS = {
  minimap: { enabled: false },
  fontSize: 13,
  fontFamily: FONT,
  scrollBeyondLastLine: false,
  automaticLayout: true,
} as EditorOptions;

/** What the diff compares the current file against, and a label for it. */
function resolveBaseline(f: OpenFile): { text: string; label: string } {
  const wantAi = (f.compare ?? (f.agentEdited ? 'ai' : 'git')) === 'ai';
  if (wantAi && f.baseContent !== undefined) return { text: f.baseContent, label: 'the version before the AI edit' };
  if (f.gitLoaded && f.gitBase !== null && f.gitBase !== undefined) {
    return { text: f.gitBase, label: f.gitBase === '' ? 'nothing (new file, not in Git yet)' : 'Git HEAD (last commit)' };
  }
  return { text: f.baseContent ?? f.savedContent, label: 'the version when it was opened' };
}

const baseName = (path: string) => path.split('/').pop() || path;

export const CenterWorkspace: React.FC = () => {
  const {
    activeProject,
    openFiles,
    activeFilePath,
    closeFile,
    setActiveFilePath,
    updateFileContent,
    markSaved,
    setFileMode,
    setFileCompare,
    setGitBase,
    setGitStatus,
  } = useAppStore();

  const activeFile = openFiles.find((f) => f.path === activeFilePath);
  const viewMode: ViewMode = activeFile?.mode ?? 'editor';

  // ---- Git baseline: fetched the first time a tab is shown as a diff (and again after the agent changes it) ----
  useEffect(() => {
    if (!activeProject || !activeFile || activeFile.mode === 'editor' || activeFile.gitLoaded) return;
    let cancelled = false;
    const path = activeFile.path;
    api
      .getGitFile(activeProject.id, path)
      .then((res) => {
        if (!cancelled) setGitBase(path, res.is_git ? (res.in_head ? res.original : '') : null);
      })
      .catch(() => {
        if (!cancelled) setGitBase(path, null);
      });
    return () => {
      cancelled = true;
    };
  }, [activeProject?.id, activeFile?.path, activeFile?.mode, activeFile?.gitLoaded]);

  // ---- "+3 -1" counts (cached by content fingerprint so typing in one tab does not re-diff the others) ----
  const statsCache = useRef(new Map<string, DiffStats | null>());
  const statsFor = useCallback((f: OpenFile): DiffStats | null => {
    const base = resolveBaseline(f).text;
    const key = hashText(base) + '|' + hashText(f.content);
    const cache = statsCache.current;
    if (!cache.has(key)) {
      if (cache.size > 300) cache.clear();
      cache.set(key, lineDiffStats(base, f.content));
    }
    return cache.get(key) ?? null;
  }, []);

  const tabStats = useMemo(() => {
    const out: Record<string, DiffStats | null> = {};
    for (const f of openFiles) {
      if (f.agentEdited || f.mode !== 'editor') out[f.path] = statsFor(f);
    }
    return out;
  }, [openFiles, statsFor]);

  // ---- saving ----
  const handleSave = useCallback(async () => {
    if (!activeProject || !activeFile || !activeFile.isDirty) return;
    try {
      await api.saveFile(activeProject.id, activeFile.path, activeFile.content);
      markSaved(activeFile.path, activeFile.content);
      api.getGitStatus(activeProject.id).then(setGitStatus).catch(() => {});
    } catch (err) {
      console.error('Failed to save file', err);
      alert(`Could not save ${activeFile.path}: ${err instanceof Error ? err.message : err}`);
    }
  }, [activeProject, activeFile, markSaved, setGitStatus]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && activeFile && viewMode === 'editor') {
        e.preventDefault();
        handleSave();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [handleSave, activeFile, viewMode]);

  // Tabs with the same file name get their parent folder in the label
  const tabLabel = (f: OpenFile) => {
    const name = baseName(f.path);
    if (openFiles.filter((o) => baseName(o.path) === name).length < 2) return name;
    const parts = f.path.split('/');
    return parts.length > 1 ? `${parts[parts.length - 2]}/${name}` : name;
  };

  const modeButton = (mode: ViewMode, label: string, icon: React.ReactNode) => (
    <button
      onClick={() => activeFile && setFileMode(activeFile.path, mode)}
      className={`px-2.5 py-1 rounded transition-colors flex items-center gap-1 ${
        viewMode === mode ? 'bg-indigo-600 text-white font-medium' : 'text-slate-400 hover:text-slate-200'
      }`}
    >
      {icon}
      <span>{label}</span>
    </button>
  );

  const baseline = activeFile ? resolveBaseline(activeFile) : null;
  const activeStats = activeFile && viewMode !== 'editor' ? tabStats[activeFile.path] ?? statsFor(activeFile) : null;
  const canChooseBase =
    !!activeFile && viewMode !== 'editor' && !!activeFile.agentEdited && activeFile.baseContent !== undefined &&
    !!activeFile.gitLoaded && activeFile.gitBase !== null && activeFile.gitBase !== undefined;
  const currentCompare = activeFile ? activeFile.compare ?? (activeFile.agentEdited ? 'ai' : 'git') : 'git';

  const renderDiff = (file: OpenFile) => {
    const base = resolveBaseline(file);
    const original = normalizeEol(base.text);
    const modified = normalizeEol(file.content);
    const identical = original === modified;
    const enc = encodeURI(file.path);
    // The Monaco models are named after the content they hold. A new version of the file therefore gets a fresh
    // model instead of reusing a stale one, which is what made diffs show old text.
    const originalPath = `inmemory://relay/diff/${hashText(original)}/before/${enc}`;
    const modifiedPath = `inmemory://relay/diff/${hashText(modified)}/after/${enc}`;
    return (
      <div className="absolute inset-0 flex flex-col">
        <div className="shrink-0 flex items-center gap-3 px-3 py-1 text-[11px] bg-slate-950/90 border-b border-slate-800 text-slate-400">
          <span className="truncate">
            Comparing <span className="text-slate-200">{base.label}</span> → current file
          </span>
          {file.deleted && <span className="text-red-300">file deleted</span>}
          {file.created && !file.deleted && <span className="text-emerald-300">new file</span>}
          {identical && !file.deleted && <span className="text-amber-300">no differences</span>}
        </div>
        <div className="relative flex-1 min-h-0">
          <div className="absolute inset-0">
            <DiffEditor
              key={`${file.path}|${viewMode}|${hashText(original)}|${hashText(modified)}`}
              height="100%"
              theme="vs-dark"
              language={languageFor(file.path)}
              original={original}
              modified={modified}
              originalModelPath={originalPath}
              modifiedModelPath={modifiedPath}
              keepCurrentOriginalModel
              keepCurrentModifiedModel
              options={viewMode === 'diff' ? SIDE_BY_SIDE_OPTIONS : CHANGES_ONLY_OPTIONS}
              loading={<div className="p-4 text-xs text-slate-500">Loading diff…</div>}
            />
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="flex-1 min-w-0 min-h-0 flex flex-col h-full bg-slate-900 border-r border-slate-800">
      {/* File Tabs & Controls */}
      <div className="shrink-0 flex items-center justify-between bg-slate-950 border-b border-slate-800 px-2 h-10 gap-2">
        <div className="flex items-center gap-1 overflow-x-auto h-full min-w-0">
          {openFiles.map((file) => {
            const active = activeFilePath === file.path;
            const stats = tabStats[file.path];
            return (
              <div
                key={file.path}
                onClick={() => setActiveFilePath(file.path)}
                title={file.path}
                className={`flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-t cursor-pointer border-t-2 transition-colors shrink-0 ${
                  active ? 'bg-slate-900 border-indigo-500 text-slate-100 font-medium' : 'border-transparent text-slate-400 hover:text-slate-200'
                }`}
              >
                {file.mode !== 'editor' && <GitCompare className="w-3 h-3 text-indigo-300 shrink-0" />}
                <span className={file.deleted ? 'line-through text-red-300' : ''}>{tabLabel(file)}</span>
                {file.agentEdited && (
                  <span title="Edited by the agent">
                    <Sparkles className="w-3 h-3 text-indigo-400" />
                  </span>
                )}
                {stats && (stats.added > 0 || stats.removed > 0) && (
                  <span className="font-mono text-[10px]">
                    <span className="text-emerald-400">+{stats.added}</span>{' '}
                    <span className="text-red-400">−{stats.removed}</span>
                  </span>
                )}
                {file.isDirty && <span className="w-1.5 h-1.5 rounded-full bg-amber-400" title="Unsaved changes" />}
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    closeFile(file.path);
                  }}
                  className="hover:text-red-400 p-0.5 rounded"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            );
          })}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {canChooseBase && activeFile && (
            <div className="flex items-center bg-slate-900 rounded p-0.5 border border-slate-800 text-[11px]">
              <button
                onClick={() => setFileCompare(activeFile.path, 'ai')}
                className={`px-2 py-1 rounded ${currentCompare === 'ai' ? 'bg-slate-700 text-white' : 'text-slate-400 hover:text-slate-200'}`}
                title="Show only what the agent just changed"
              >
                vs before AI
              </button>
              <button
                onClick={() => setFileCompare(activeFile.path, 'git')}
                className={`px-2 py-1 rounded ${currentCompare === 'git' ? 'bg-slate-700 text-white' : 'text-slate-400 hover:text-slate-200'}`}
                title="Show everything that differs from the last commit"
              >
                vs Git
              </button>
            </div>
          )}

          {activeStats && (
            <span className="font-mono text-[11px]">
              <span className="text-emerald-400">+{activeStats.added}</span>{' '}
              <span className="text-red-400">−{activeStats.removed}</span>
            </span>
          )}

          {activeFile && (
            <div className="flex items-center bg-slate-900 rounded p-0.5 border border-slate-800 text-xs">
              {modeButton('editor', 'Editor', <Code className="w-3.5 h-3.5" />)}
              {modeButton('diff', 'Full Diff', <GitCompare className="w-3.5 h-3.5" />)}
              {modeButton('modified_parts', 'Modified Parts', <GitCompare className="w-3.5 h-3.5" />)}
            </div>
          )}

          {activeFile && viewMode === 'editor' && (
            <button
              onClick={handleSave}
              disabled={!activeFile.isDirty}
              className="flex items-center gap-1 text-xs bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 px-2.5 py-1 rounded transition-colors"
              title="Save (Ctrl+S)"
            >
              <Save className="w-3.5 h-3.5" />
              <span>Save</span>
            </button>
          )}
        </div>
      </div>

      {/* Main Workspace Content */}
      <div className="flex-1 min-h-0 relative overflow-hidden">
        {activeFile && viewMode !== 'editor' && baseline ? (
          renderDiff(activeFile)
        ) : activeFile ? (
          <div className="absolute inset-0">
            <Editor
              key={activeFile.path}
              height="100%"
              language={languageFor(activeFile.path)}
              theme="vs-dark"
              value={activeFile.content}
              onChange={(val) => updateFileContent(activeFile.path, val ?? '')}
              options={EDITOR_OPTIONS}
            />
          </div>
        ) : (
          <div className="flex flex-col items-center justify-center h-full text-slate-600 gap-2">
            <Code className="w-10 h-10 stroke-[1.5]" />
            <p className="text-sm">Select a file from the explorer to view and edit</p>
            <p className="text-xs text-slate-700">Files the agent changes, and files you open from the Git tab, open here as diffs.</p>
          </div>
        )}
      </div>
    </div>
  );
};

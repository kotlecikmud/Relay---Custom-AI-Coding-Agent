import React, { useEffect, useState } from 'react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import { syncWorkspace } from '../utils/workspaceSync';
import { Folder, FileCode, ChevronRight, ChevronDown, GitBranch, Plus, MessageSquare, Trash2, RefreshCw, PanelLeftClose, FolderInput } from 'lucide-react';
import { ChangeRootModal } from './ChangeRootModal';
import type { FileItem } from '../types';

export const LeftSidebar: React.FC = () => {
  const {
    activeProject,
    sessions,
    activeSession,
    fileTree,
    gitStatus,
    openFile,
    setGitBase,
    setActiveSession,
    setSessions,
    toggleLeftSidebar,
  } = useAppStore();
  const [activeTab, setActiveTab] = useState<'files' | 'git' | 'sessions'>('files');
  const [newSessionTitle, setNewSessionTitle] = useState('');
  const [showChangeRoot, setShowChangeRoot] = useState(false);
  const [showNewSession, setShowNewSession] = useState(false);

  // The Git tab only makes sense when the project's ROOT folder is a Git repository (the backend does not look in parent folders).
  // Unknown (status not loaded yet) is not "no repository", so the tab is only disabled once the status says so.
  const gitDisabled = gitStatus?.is_git === false;
  useEffect(() => {
    if (gitDisabled && activeTab === 'git') setActiveTab('files');
  }, [gitDisabled, activeTab]);

  const handleCreateSession = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeProject || !newSessionTitle.trim()) return;
    const sess = await api.createSession(activeProject.id, {
      title: newSessionTitle.trim(),
    });
    setSessions([sess, ...sessions]);
    setActiveSession(sess);
    setNewSessionTitle('');
    setShowNewSession(false);
  };

  const handleFileClick = async (item: FileItem) => {
    if (item.type === 'file' && activeProject) {
      try {
        const res = await api.getFile(activeProject.id, item.path);
        openFile(item.path, res.content);
      } catch (err) {
        console.error('Failed to read file', err);
      }
    }
  };

  // Git tab: open a changed file in the centre workspace as a diff against the last commit
  const handleGitFileClick = async (path: string) => {
    if (!activeProject) return;
    try {
      const res = await api.getGitFile(activeProject.id, path);
      if (res.binary || res.too_large) {
        alert(`${path} is a binary or very large file; it cannot be shown as a text diff.`);
        return;
      }
      openFile(path, res.current, 'diff', undefined, { deleted: !res.exists });
      setGitBase(path, res.is_git ? (res.in_head ? res.original : '') : null);
    } catch (err) {
      console.error('Failed to open git file', err);
      alert(`Could not open ${path}: ${err instanceof Error ? err.message : err}`);
    }
  };

  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);

  // Re-reads the file tree AND the git status from disk, and tells open diffs to re-read their baseline.
  // Not awaited and never disabled: the click returns immediately, the spinner shows while the (forced) request runs, the old
  // data stays visible, and pressing it again just starts a fresh request. A failure shows its reason instead of hanging.
  const refreshGit = () => {
    if (!activeProject) return;
    const projectId = activeProject.id;
    setRefreshing(true);
    setRefreshError(null);
    useAppStore.getState().invalidateGitBases();
    syncWorkspace(projectId, { force: true })
      .then((result) => {
        if (!result.ok) setRefreshError(result.gitError || result.treeError || 'Could not refresh.');
      })
      .finally(() => setRefreshing(false));
  };

  const GitFileRow: React.FC<{ path: string; marker: string; color: string }> = ({ path, marker, color }) => (
    <button
      onClick={() => handleGitFileClick(path)}
      title={`Open ${path} as a diff`}
      className="w-full flex items-center gap-1.5 text-left font-mono text-[11px] py-0.5 px-1 rounded hover:bg-slate-900 cursor-pointer"
    >
      <span className={`${color} w-3 shrink-0`}>{marker}</span>
      <span className={`${color} truncate`}>{path}</span>
    </button>
  );

  const renderTree = (items: FileItem[], depth = 0) => {
    return items.map((item) => (
      <TreeItem key={item.path} item={item} depth={depth} onSelect={handleFileClick} />
    ));
  };

  return (
    <div className="w-64 bg-slate-950 border-r border-slate-800 flex flex-col h-full text-slate-300 select-none">
      {/* Workspace Header */}
      <div className="p-3 border-b border-slate-800 flex items-center justify-between">
        <div className="truncate">
          <h2 className="text-sm font-semibold text-slate-100 truncate">{activeProject?.name || 'Workspace'}</h2>
          <p className="text-[11px] text-slate-500 truncate">{activeProject?.path}</p>
        </div>
        <button
          onClick={() => setShowChangeRoot(true)}
          className="p-1 text-slate-400 hover:text-white hover:bg-slate-800 rounded transition-colors ml-1"
          title="Change root directory"
        >
          <FolderInput className="w-4 h-4" />
        </button>
        <button
          onClick={toggleLeftSidebar}
          className="p-1 text-slate-400 hover:text-white hover:bg-slate-800 rounded transition-colors ml-1"
          title="Collapse Left Sidebar"
        >
          <PanelLeftClose className="w-4 h-4" />
        </button>
      </div>
      {showChangeRoot && activeProject && (
        <ChangeRootModal
          project={activeProject}
          onClose={() => setShowChangeRoot(false)}
          onChanged={(updated) => {
            const s = useAppStore.getState();
            s.openFiles.forEach((f) => s.closeFile(f.path));      // they belong to the old folder
            s.setProjects(s.projects.map((p) => (p.id === updated.id ? updated : p)));
            s.setFileTree([]);
            s.setGitStatus(null);
            s.setActiveProject(updated);                          // the workspace layout reloads tree and git status for the new root
            setShowChangeRoot(false);
          }}
        />
      )}
      {/* Navigation Tabs */}
      <div className="flex border-b border-slate-800 text-xs">
        <button
          onClick={() => setActiveTab('files')}
          className={`flex-1 py-2 text-center border-b-2 font-medium transition-colors ${
            activeTab === 'files' ? 'border-indigo-500 text-white' : 'border-transparent text-slate-400 hover:text-slate-200'
          }`}
        >
          Files
        </button>
        <button
          onClick={() => { if (!gitDisabled) setActiveTab('git'); }}
          disabled={gitDisabled}
          aria-disabled={gitDisabled}
          title={gitDisabled ? "No Git repository found in the project's root folder" : undefined}
          className={`flex-1 py-2 text-center border-b-2 font-medium transition-colors ${
            gitDisabled
              ? 'border-transparent text-slate-600 cursor-not-allowed'
              : activeTab === 'git' ? 'border-indigo-500 text-white' : 'border-transparent text-slate-400 hover:text-slate-200'
          }`}
        >
          Git
        </button>
        <button
          onClick={() => setActiveTab('sessions')}
          className={`flex-1 py-2 text-center border-b-2 font-medium transition-colors ${
            activeTab === 'sessions' ? 'border-indigo-500 text-white' : 'border-transparent text-slate-400 hover:text-slate-200'
          }`}
        >
          Sessions
        </button>
      </div>

      {/* Tab Content */}
      <div className="flex-1 overflow-y-auto p-2">
        {activeTab === 'files' && (
          <div className="space-y-0.5">
            <div className="flex items-center justify-between px-1 pb-1">
              <span className="text-[10px] uppercase font-semibold text-slate-500">Files</span>
              <button onClick={refreshGit} className="text-slate-500 hover:text-slate-200 p-0.5" title="Refresh file tree and git status">
                <RefreshCw className={`w-3 h-3 ${refreshing ? 'animate-spin' : ''}`} />
              </button>
            </div>
            {refreshError && <p className="text-[11px] text-amber-400 px-1 pb-1">{refreshError}</p>}
            {renderTree(fileTree)}
          </div>
        )}

        {activeTab === 'git' && (
          <div className="space-y-4 text-xs">
            <div>
              <span className="text-slate-500 uppercase font-semibold text-[10px]">Current Branch</span>
              <div className="flex items-center gap-1.5 mt-1 text-slate-200 font-mono">
                <GitBranch className="w-3.5 h-3.5 text-indigo-400" />
                {gitStatus?.branch || 'main'}
              </div>
            </div>

            <div>
              <div className="flex items-center justify-between">
                <span className="text-slate-500 uppercase font-semibold text-[10px]">Changed Files</span>
                <button onClick={refreshGit} className="text-slate-500 hover:text-slate-200 p-0.5" title="Refresh git status">
                  <RefreshCw className={`w-3 h-3 ${refreshing ? 'animate-spin' : ''}`} />
                </button>
              </div>
              {refreshError && <p className="text-[11px] text-amber-400 mt-1">{refreshError}</p>}
              {gitStatus?.hidden_untracked && gitStatus.hidden_untracked.length > 0 && (
                <p className="text-[10px] text-slate-500 mt-1">
                  Not listed (environment / build folders): {gitStatus.hidden_untracked.join(', ')} - add them to .gitignore.
                </p>
              )}
              {gitStatus?.untracked_truncated && (
                <p className="text-[10px] text-slate-500 mt-1">Only the first untracked files are listed.</p>
              )}
              {gitStatus?.modified && gitStatus.modified.length > 0 ? (
                <div className="mt-1 space-y-0.5">
                  {gitStatus.modified.map((f) => (
                    <GitFileRow key={f} path={f} marker="M" color="text-amber-400" />
                  ))}
                </div>
              ) : (
                <p className="text-slate-500 text-[11px] mt-1">Working tree clean</p>
              )}
            </div>

            {gitStatus?.staged && gitStatus.staged.filter((f) => !gitStatus.modified?.includes(f)).length > 0 && (
              <div>
                <span className="text-slate-500 uppercase font-semibold text-[10px]">Staged Files</span>
                <div className="mt-1 space-y-0.5">
                  {gitStatus.staged
                    .filter((f) => !gitStatus.modified?.includes(f))
                    .map((f) => (
                      <GitFileRow key={f} path={f} marker="S" color="text-sky-400" />
                    ))}
                </div>
              </div>
            )}

            {gitStatus?.untracked && gitStatus.untracked.length > 0 && (
              <div>
                <span className="text-slate-500 uppercase font-semibold text-[10px]">Untracked Files</span>
                <div className="mt-1 space-y-0.5">
                  {gitStatus.untracked.map((f) => (
                    <GitFileRow key={f} path={f} marker="?" color="text-emerald-400" />
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {activeTab === 'sessions' && (
          <div className="space-y-2">
            <div className="flex justify-between items-center mb-1">
              <span className="text-[10px] uppercase font-semibold text-slate-500">Active Sessions</span>
              <button
                onClick={() => setShowNewSession(!showNewSession)}
                className="text-slate-400 hover:text-white p-0.5"
              >
                <Plus className="w-3.5 h-3.5" />
              </button>
            </div>

            {showNewSession && (
              <form onSubmit={handleCreateSession} className="mb-2 space-y-1">
                <input
                  type="text"
                  placeholder="Session title..."
                  value={newSessionTitle}
                  onChange={(e) => setNewSessionTitle(e.target.value)}
                  className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 focus:outline-none"
                />
              </form>
            )}

            <div className="space-y-1">
              {sessions.map((sess) => (
                <div
                  key={sess.id}
                  onClick={() => setActiveSession(sess)}
                  className={`w-full text-left px-2 py-1.5 rounded text-xs flex items-center justify-between group cursor-pointer transition-colors ${
                    activeSession?.id === sess.id
                      ? 'bg-indigo-600 text-white font-medium'
                      : 'text-slate-400 hover:bg-slate-900 hover:text-slate-200'
                  }`}
                >
                  <div className="flex items-center gap-2 truncate flex-1">
                    <MessageSquare className="w-3.5 h-3.5 shrink-0" />
                    <span className="truncate">{sess.title}</span>
                  </div>
                  <button
                    onClick={async (e) => {
                      e.stopPropagation();
                      if (!confirm(`Delete session "${sess.title}"?`)) return;
                      try {
                        await api.deleteSession(sess.id);
                        const remaining = sessions.filter((s) => s.id !== sess.id);
                        setSessions(remaining);
                        if (activeSession?.id === sess.id) {
                          if (remaining.length > 0) {
                            setActiveSession(remaining[0]);
                          } else if (activeProject) {
                            const newSess = await api.createSession(activeProject.id, {
                              title: 'Main Session',
                              approval_mode: 'Supervised',
                            });
                            setSessions([newSess]);
                            setActiveSession(newSess);
                          } else {
                            setActiveSession(null);
                          }
                        }
                      } catch (err: any) {
                        console.error('Failed to delete session:', err);
                        alert(`Failed to delete session: ${err.message || err}`);
                      }
                    }}
                    className="text-slate-400 hover:text-red-300 p-1 rounded transition-colors"
                    title="Delete session"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

const TreeItem: React.FC<{ item: FileItem; depth: number; onSelect: (item: FileItem) => void }> = ({
  item,
  depth,
  onSelect,
}) => {
  const [expanded, setExpanded] = useState(false);

  if (item.type === 'directory') {
    return (
      <div>
        <div
          onClick={() => setExpanded(!expanded)}
          style={{ paddingLeft: `${depth * 12 + 8}px` }}
          className="flex items-center gap-1.5 py-1 text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-900/60 rounded cursor-pointer"
        >
          {expanded ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
          <Folder className="w-3.5 h-3.5 text-indigo-400/80" />
          <span className="truncate">{item.name}</span>
        </div>
        {expanded && item.children && (
          <div>
            {item.children.map((child) => (
              <TreeItem key={child.path} item={child} depth={depth + 1} onSelect={onSelect} />
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      onClick={() => onSelect(item)}
      style={{ paddingLeft: `${depth * 12 + 18}px` }}
      className="flex items-center gap-1.5 py-1 text-xs text-slate-300 hover:text-white hover:bg-slate-900/80 rounded cursor-pointer"
    >
      <FileCode className="w-3.5 h-3.5 text-slate-500" />
      <span className="truncate">{item.name}</span>
    </div>
  );
};

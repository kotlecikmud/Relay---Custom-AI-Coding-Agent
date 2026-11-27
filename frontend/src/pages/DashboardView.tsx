import React, { useState } from 'react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import {
  FolderPlus,
  ArrowRight,
  Plus,
  Trash2,
  Folder,
  Shield,
  Zap,
  AlertTriangle,
  X,
  FileCode,
  Download,
  Upload,
  FolderInput,
} from 'lucide-react';
import { ChangeRootModal } from '../components/ChangeRootModal';

export const DashboardView: React.FC = () => {
  const { projects, setProjects, setActiveProject, setCurrentView, setActiveSession, setSessions } = useAppStore();

  // Modal states
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showImportModal, setShowImportModal] = useState(false);
  const [projectToDelete, setProjectToDelete] = useState<any | null>(null);
  const [projectToMove, setProjectToMove] = useState<any | null>(null);
  const [deleteFilesOnDisk, setDeleteFilesOnDisk] = useState(false);

  // Import states
  const [importJsonData, setImportJsonData] = useState<any | null>(null);
  const [importWorkingPath, setImportWorkingPath] = useState('');
  const [importProjectName, setImportProjectName] = useState('');
  const [importFileName, setImportFileName] = useState('');

  const handleImportFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setImportFileName(file.name);
    const reader = new FileReader();
    reader.onload = (evt) => {
      try {
        const parsed = JSON.parse(evt.target?.result as string);
        setImportJsonData(parsed);
        if (parsed?.project?.name && !importProjectName) {
          setImportProjectName(parsed.project.name);
        }
      } catch (err: any) {
        setError('Invalid JSON export file: ' + err.message);
      }
    };
    reader.readAsText(file);
  };

  const handleImportSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!importJsonData) {
      setError('Please select a project export JSON file.');
      return;
    }
    if (!importWorkingPath.trim()) {
      setError('Please point to the working directory absolute path on this local installation.');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.importProject({
        export_data: importJsonData,
        path: importWorkingPath.trim(),
        name: importProjectName.trim() || undefined,
      });
      const updatedProjects = await api.getProjects();
      setProjects(updatedProjects);
      setShowImportModal(false);
      await handleOpenProject(res.project);
    } catch (err: any) {
      setError(err.message || 'Failed to import project');
    } finally {
      setLoading(false);
    }
  };

  // New Project Form states
  const [creationType, setCreationType] = useState<'empty' | 'import' | 'clone'>('empty');
  const [safetyMode, setSafetyMode] = useState<'Autonomous' | 'Supervised'>('Supervised');
  const [projectName, setProjectName] = useState('');
  const [importPath, setImportPath] = useState('');
  const [remoteUrl, setRemoteUrl] = useState('');
  const [remoteBranch, setRemoteBranch] = useState('main');
  const [authToken, setAuthToken] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleOpenProject = async (project: any) => {
    setActiveProject(project);
    const sessions = await api.getSessions(project.id);
    setSessions(sessions);
    if (sessions.length > 0) {
      setActiveSession(sessions[0]);
    } else {
      const newSess = await api.createSession(project.id, {
        title: 'Main Session',
        approval_mode: safetyMode,
      });
      setSessions([newSess]);
      setActiveSession(newSess);
    }
    setCurrentView('workspace');
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      let payload: any = {
        name: projectName.trim() || undefined,
        creation_type: creationType,
        approval_mode: safetyMode,
      };

      if (creationType === 'empty') {
        payload.name = projectName.trim() || 'New Project';
      } else if (creationType === 'import') {
        if (!importPath.trim()) throw new Error('Existing directory path is required');
        payload.path = importPath.trim();
      } else if (creationType === 'clone') {
        if (!remoteUrl.trim()) throw new Error('Repository URL is required');
        payload.remote_url = remoteUrl.trim();
        payload.branch = remoteBranch.trim() || 'main';
        if (authToken.trim()) payload.auth_token = authToken.trim();
      }

      const proj = await api.createProject(payload);
      if (proj.detail) throw new Error(proj.detail);

      setProjects([proj, ...projects]);
      setShowCreateModal(false);
      // Reset form
      setProjectName('');
      setImportPath('');
      setRemoteUrl('');
      setAuthToken('');

      await handleOpenProject(proj);
    } catch (err: any) {
      setError(err.message || 'Failed to create project');
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteProject = async () => {
    if (!projectToDelete) return;
    setLoading(true);
    setError(null);
    try {
      await api.deleteProject(projectToDelete.id, deleteFilesOnDisk);
      setProjects(projects.filter((p) => p.id !== projectToDelete.id));
      setProjectToDelete(null);
      setDeleteFilesOnDisk(false);
    } catch (err: any) {
      setError(err.message || 'Failed to remove project');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex-1 bg-slate-900 text-slate-100 p-8 overflow-y-auto">
      <div className="max-w-5xl mx-auto space-y-8">
        {/* Header with Title & "+ New Project" Button */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-slate-800 pb-6">
          <div>
            <h1 className="text-3xl font-bold tracking-tight">AI Coding Workstation</h1>
            <p className="text-slate-400 mt-1 text-sm">
              Local-first autonomous software workstation with multi-model AI capabilities.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <button
              onClick={() => {
                setShowImportModal(true);
                setImportJsonData(null);
                setImportWorkingPath('');
                setImportProjectName('');
                setImportFileName('');
                setError(null);
              }}
              className="bg-slate-900 hover:bg-slate-800 text-slate-200 border border-slate-800 font-medium px-4 py-2.5 rounded-xl text-sm flex items-center gap-2 transition-all hover:scale-[1.02]"
            >
              <Upload className="w-4 h-4 text-indigo-400" />
              <span>Import Project</span>
            </button>
            <button
              onClick={() => {
                setShowCreateModal(true);
                setError(null);
              }}
              className="bg-indigo-600 hover:bg-indigo-500 text-white font-medium px-4 py-2.5 rounded-xl text-sm flex items-center gap-2 shadow-lg shadow-indigo-600/20 transition-all hover:scale-[1.02]"
            >
              <Plus className="w-4 h-4" />
              <span>+ New Project</span>
            </button>
          </div>
        </div>

        {error && (
          <div className="p-4 bg-red-950/50 border border-red-700/50 rounded-xl text-red-200 text-sm flex items-center justify-between">
            <span>{error}</span>
            <button onClick={() => setError(null)} className="text-red-400 hover:text-white">
              <X className="w-4 h-4" />
            </button>
          </div>
        )}

        {/* Projects Grid */}
        <div>
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm uppercase tracking-wider font-semibold text-slate-400">
              Registered Projects ({projects.length})
            </h2>
          </div>

          {projects.length === 0 ? (
            <div className="text-center py-16 border border-dashed border-slate-800 rounded-2xl bg-slate-950/40 space-y-4">
              <div className="w-12 h-12 rounded-full bg-slate-900 text-indigo-400 flex items-center justify-center mx-auto">
                <Folder className="w-6 h-6" />
              </div>
              <div>
                <p className="text-slate-300 font-medium">No projects registered yet</p>
                <p className="text-slate-500 text-xs mt-1">
                  Create an empty folder, import an existing workspace directory, or clone from Git.
                </p>
              </div>
              <button
                onClick={() => setShowCreateModal(true)}
                className="inline-flex items-center gap-1.5 text-xs bg-indigo-600 hover:bg-indigo-500 text-white font-medium px-4 py-2 rounded-lg transition-colors"
              >
                <Plus className="w-3.5 h-3.5" /> Create Your First Project
              </button>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {projects.map((proj) => (
                <div
                  key={proj.id}
                  className="p-5 bg-slate-950 border border-slate-800 hover:border-indigo-500/50 rounded-xl transition-all hover:shadow-lg group flex flex-col justify-between relative"
                >
                  <div>
                    <div className="flex justify-between items-start gap-2">
                      <div
                        onClick={() => handleOpenProject(proj)}
                        className="cursor-pointer flex-1"
                      >
                        <h3 className="font-semibold text-lg text-slate-100 group-hover:text-indigo-400 transition-colors">
                          {proj.name}
                        </h3>
                        <p className="text-xs text-slate-500 truncate max-w-sm mt-1">{proj.path}</p>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="px-2 py-0.5 text-[11px] font-medium rounded bg-slate-900 text-slate-400 border border-slate-800">
                          {proj.project_type}
                        </span>
                        <button
                          onClick={async (e) => {
                            e.stopPropagation();
                            try {
                              const res = await api.exportProject(proj.id);
                              const dataStr = "data:text/json;charset=utf-8," + encodeURIComponent(JSON.stringify(res, null, 2));
                              const downloadAnchor = document.createElement('a');
                              downloadAnchor.setAttribute("href", dataStr);
                              downloadAnchor.setAttribute("download", `${proj.name.toLowerCase().replace(/[^a-z0-9]/g, '-')}-export.json`);
                              document.body.appendChild(downloadAnchor);
                              downloadAnchor.click();
                              downloadAnchor.remove();
                            } catch (err: any) {
                              setError(err.message || 'Failed to export project');
                            }
                          }}
                          className="p-1.5 text-slate-500 hover:text-indigo-400 hover:bg-indigo-950/40 rounded-lg transition-colors"
                          title="Export Project (JSON)"
                        >
                          <Download className="w-4 h-4" />
                        </button>
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            setProjectToMove(proj);
                          }}
                          className="p-1.5 text-slate-500 hover:text-indigo-400 hover:bg-indigo-950/40 rounded-lg transition-colors"
                          title="Change root directory"
                        >
                          <FolderInput className="w-4 h-4" />
                        </button>
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            setProjectToDelete(proj);
                            setDeleteFilesOnDisk(false);
                          }}
                          className="p-1.5 text-slate-500 hover:text-red-400 hover:bg-red-950/40 rounded-lg transition-colors"
                          title="Remove Project"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      </div>
                    </div>

                    <div className="flex gap-1.5 flex-wrap mt-4">
                      {proj.detected_languages?.map((lang) => (
                        <span
                          key={lang}
                          className="text-[11px] bg-slate-900 border border-slate-800 px-2 py-0.5 rounded text-slate-400"
                        >
                          {lang}
                        </span>
                      ))}
                      {proj.detected_frameworks?.map((fw) => (
                        <span
                          key={fw}
                          className="text-[11px] bg-indigo-950/40 border border-indigo-900/40 px-2 py-0.5 rounded text-indigo-300"
                        >
                          {fw}
                        </span>
                      ))}
                    </div>
                  </div>

                  <div
                    onClick={() => handleOpenProject(proj)}
                    className="mt-5 pt-3 border-t border-slate-900 flex justify-between items-center text-xs text-slate-400 cursor-pointer"
                  >
                    <span>
                      Branch: <span className="text-slate-200 font-mono">{proj.default_branch || 'main'}</span>
                    </span>
                    <span className="flex items-center gap-1 text-indigo-400 group-hover:translate-x-0.5 transition-transform font-medium">
                      Open Workspace <ArrowRight className="w-3.5 h-3.5" />
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* "+ New Project" Modal */}
      {showCreateModal && (
        <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-lg overflow-hidden shadow-2xl">
            <div className="p-5 border-b border-slate-800 flex items-center justify-between">
              <h2 className="text-lg font-semibold text-slate-100 flex items-center gap-2">
                <FolderPlus className="w-5 h-5 text-indigo-400" /> Create / Add New Project
              </h2>
              <button
                onClick={() => setShowCreateModal(false)}
                className="text-slate-400 hover:text-white p-1 rounded-lg"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleCreateSubmit} className="p-6 space-y-5">
              {/* Operation Safety Mode */}
              <div>
                <label className="block text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
                  Execution Safety Mode
                </label>
                <div className="grid grid-cols-2 gap-3">
                  <div
                    onClick={() => setSafetyMode('Supervised')}
                    className={`p-3 rounded-xl border cursor-pointer transition-all ${
                      safetyMode === 'Supervised'
                        ? 'border-indigo-500 bg-indigo-950/30 text-white'
                        : 'border-slate-800 bg-slate-900/40 text-slate-400 hover:border-slate-700'
                    }`}
                  >
                    <div className="flex items-center gap-2 font-medium text-xs mb-1">
                      <Shield className="w-4 h-4 text-emerald-400" />
                      <span>Supervised</span>
                    </div>
                    <p className="text-[11px] text-slate-400">
                      Prompts for manual user approval before terminal commands or deletions.
                    </p>
                  </div>

                  <div
                    onClick={() => setSafetyMode('Autonomous')}
                    className={`p-3 rounded-xl border cursor-pointer transition-all ${
                      safetyMode === 'Autonomous'
                        ? 'border-indigo-500 bg-indigo-950/30 text-white'
                        : 'border-slate-800 bg-slate-900/40 text-slate-400 hover:border-slate-700'
                    }`}
                  >
                    <div className="flex items-center gap-2 font-medium text-xs mb-1">
                      <Zap className="w-4 h-4 text-amber-400" />
                      <span>Autonomous</span>
                    </div>
                    <p className="text-[11px] text-slate-400">
                      Agent runs commands and edits autonomously without interruption.
                    </p>
                  </div>
                </div>
              </div>

              {/* Project Name */}
              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1">Project Name</label>
                <input
                  type="text"
                  required
                  value={projectName}
                  onChange={(e) => setProjectName(e.target.value)}
                  placeholder="e.g. My NextJS App"
                  className="w-full bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
                />
              </div>

              {/* Creation Options Radio/Tabs */}
              <div>
                <label className="block text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
                  Project Workspace Source
                </label>
                <div className="grid grid-cols-3 gap-2">
                  <button
                    type="button"
                    onClick={() => setCreationType('empty')}
                    className={`py-2 px-2 text-xs font-medium rounded-lg border text-center transition-all ${
                      creationType === 'empty'
                        ? 'bg-indigo-600 text-white border-indigo-500'
                        : 'bg-slate-900 text-slate-400 border-slate-800 hover:text-white'
                    }`}
                  >
                    Empty Folder
                  </button>
                  <button
                    type="button"
                    onClick={() => setCreationType('import')}
                    className={`py-2 px-2 text-xs font-medium rounded-lg border text-center transition-all ${
                      creationType === 'import'
                        ? 'bg-indigo-600 text-white border-indigo-500'
                        : 'bg-slate-900 text-slate-400 border-slate-800 hover:text-white'
                    }`}
                  >
                    Import Dir
                  </button>
                  <button
                    type="button"
                    onClick={() => setCreationType('clone')}
                    className={`py-2 px-2 text-xs font-medium rounded-lg border text-center transition-all ${
                      creationType === 'clone'
                        ? 'bg-indigo-600 text-white border-indigo-500'
                        : 'bg-slate-900 text-slate-400 border-slate-800 hover:text-white'
                    }`}
                  >
                    Clone Git
                  </button>
                </div>
              </div>

              {/* Option 1: Empty Folder */}
              {creationType === 'empty' && (
                <div className="p-3 bg-slate-900/60 border border-slate-800 rounded-xl text-xs text-slate-400 space-y-1">
                  <p className="flex items-center gap-1.5 text-slate-300 font-medium">
                    <FileCode className="w-4 h-4 text-indigo-400" /> New Empty Project
                  </p>
                  <p>
                    Creates a dedicated new folder inside your configured projects directory with an initialized README.
                  </p>
                </div>
              )}

              {/* Option 2: Import Dir */}
              {creationType === 'import' && (
                <div className="space-y-2">
                  <label className="block text-xs font-medium text-slate-300">
                    Existing Directory Path (Absolute) *
                  </label>
                  <input
                    type="text"
                    required
                    value={importPath}
                    onChange={(e) => setImportPath(e.target.value)}
                    placeholder="/home/user/my-existing-project"
                    className="w-full bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-indigo-500"
                  />
                  <p className="text-[11px] text-slate-500">
                    The agent will work in-place in this directory.
                  </p>
                </div>
              )}

              {/* Option 3: Clone Git */}
              {creationType === 'clone' && (
                <div className="space-y-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-300 mb-1">
                      Repository URL *
                    </label>
                    <input
                      type="text"
                      required
                      value={remoteUrl}
                      onChange={(e) => setRemoteUrl(e.target.value)}
                      placeholder="https://github.com/org/repo.git"
                      className="w-full bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-indigo-500"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-xs font-medium text-slate-300 mb-1">Branch</label>
                      <input
                        type="text"
                        value={remoteBranch}
                        onChange={(e) => setRemoteBranch(e.target.value)}
                        placeholder="main"
                        className="w-full bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-slate-300 mb-1">
                        Token (Optional)
                      </label>
                      <input
                        type="password"
                        value={authToken}
                        onChange={(e) => setAuthToken(e.target.value)}
                        placeholder="ghp_xxxx"
                        className="w-full bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-indigo-500"
                      />
                    </div>
                  </div>
                </div>
              )}

              <div className="pt-2 flex justify-end gap-3">
                <button
                  type="button"
                  onClick={() => setShowCreateModal(false)}
                  className="px-4 py-2 rounded-lg text-sm text-slate-400 hover:text-white hover:bg-slate-900 transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={loading}
                  className="bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white font-medium px-5 py-2 rounded-lg text-sm transition-colors"
                >
                  {loading ? 'Creating Project...' : 'Create & Open'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Delete Confirmation Modal */}
      {projectToDelete && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-md p-6 space-y-4 shadow-2xl">
            <div className="flex items-center gap-3 text-red-400">
              <div className="p-2 bg-red-950/60 border border-red-800/60 rounded-xl">
                <AlertTriangle className="w-5 h-5 text-red-400" />
              </div>
              <div>
                <h3 className="font-semibold text-slate-100">Remove Project</h3>
                <p className="text-xs text-slate-400">Are you sure you want to remove this project?</p>
              </div>
            </div>

            <div className="p-3 bg-slate-900/60 rounded-xl text-xs space-y-1">
              <p className="font-medium text-slate-200">{projectToDelete.name}</p>
              <p className="text-slate-500 font-mono truncate">{projectToDelete.path}</p>
            </div>

            {/* Checkbox: Also delete files on disk (disabled/unchecked by default) */}
            <label className="flex items-start gap-2.5 p-3 rounded-xl border border-slate-800 bg-slate-900/30 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={deleteFilesOnDisk}
                onChange={(e) => setDeleteFilesOnDisk(e.target.checked)}
                className="mt-0.5 rounded border-slate-700 bg-slate-900 text-red-600 focus:ring-0 w-4 h-4"
              />
              <div className="text-xs">
                <span className="font-medium text-red-300">Also delete project files from disk</span>
                <p className="text-slate-500 text-[11px] mt-0.5">
                  Permanently deletes the directory on your system.
                </p>
              </div>
            </label>

            <div className="flex justify-end gap-3 pt-2">
              <button
                type="button"
                onClick={() => {
                  setProjectToDelete(null);
                  setDeleteFilesOnDisk(false);
                }}
                className="px-4 py-2 rounded-lg text-xs font-medium text-slate-400 hover:text-white hover:bg-slate-900 transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleDeleteProject}
                disabled={loading}
                className="px-4 py-2 rounded-lg text-xs font-medium bg-red-600 hover:bg-red-500 text-white transition-colors"
              >
                {loading ? 'Removing...' : 'Confirm Remove'}
              </button>
            </div>
          </div>
        </div>
      )}

      {projectToMove && (
        <ChangeRootModal
          project={projectToMove}
          onClose={() => setProjectToMove(null)}
          onChanged={(updated) => {
            setProjects(projects.map((p) => (p.id === updated.id ? updated : p)));
            setProjectToMove(null);
          }}
        />
      )}

      {/* Import Project Modal */}
      {showImportModal && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-lg p-6 space-y-6 shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-800 pb-4">
              <div className="flex items-center gap-3">
                <div className="p-2 bg-indigo-950/60 border border-indigo-800/60 rounded-xl">
                  <Upload className="w-5 h-5 text-indigo-400" />
                </div>
                <div>
                  <h3 className="text-lg font-semibold text-slate-100">Import Project</h3>
                  <p className="text-xs text-slate-400">Restore project metadata, sessions & configuration</p>
                </div>
              </div>
              <button
                onClick={() => setShowImportModal(false)}
                className="text-slate-400 hover:text-slate-200 p-1 rounded-lg hover:bg-slate-900"
              >
                ✕
              </button>
            </div>

            <form onSubmit={handleImportSubmit} className="space-y-4">
              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1.5">
                  Project Export JSON File *
                </label>
                <div className="flex items-center gap-2">
                  <label className="flex-1 flex items-center justify-center gap-2 px-4 py-2.5 bg-slate-900 border border-slate-800 hover:border-slate-700 rounded-xl cursor-pointer text-sm text-slate-300 transition-all">
                    <Upload className="w-4 h-4 text-slate-400" />
                    <span className="truncate">{importFileName || 'Choose export json...'}</span>
                    <input
                      type="file"
                      accept=".json"
                      onChange={handleImportFileChange}
                      className="hidden"
                    />
                  </label>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1.5">
                  Working Directory Absolute Path *
                </label>
                <p className="text-[11px] text-slate-400 mb-1.5">
                  Point to the absolute path of the workspace folder on this local installation.
                </p>
                <input
                  type="text"
                  value={importWorkingPath}
                  onChange={(e) => setImportWorkingPath(e.target.value)}
                  placeholder="e.g. C:\MyProjects\RelayApp or /home/user/projects/relay"
                  className="w-full bg-slate-900 border border-slate-800 focus:border-indigo-500 rounded-xl px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-600 focus:outline-none"
                  required
                />
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1.5">
                  Project Name (Optional Override)
                </label>
                <input
                  type="text"
                  value={importProjectName}
                  onChange={(e) => setImportProjectName(e.target.value)}
                  placeholder="Leave blank to use original name"
                  className="w-full bg-slate-900 border border-slate-800 focus:border-indigo-500 rounded-xl px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-600 focus:outline-none"
                />
              </div>

              {error && (
                <div className="p-3 bg-red-950/40 border border-red-800/60 rounded-xl text-xs text-red-300">
                  {error}
                </div>
              )}

              <div className="flex justify-end gap-3 pt-2">
                <button
                  type="button"
                  onClick={() => setShowImportModal(false)}
                  className="px-4 py-2.5 rounded-xl text-xs font-medium text-slate-400 hover:text-white hover:bg-slate-900 transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={loading || !importJsonData || !importWorkingPath.trim()}
                  className="px-5 py-2.5 rounded-xl text-xs font-medium bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white transition-colors shadow-lg shadow-indigo-600/20"
                >
                  {loading ? 'Importing Project...' : 'Import Project'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};

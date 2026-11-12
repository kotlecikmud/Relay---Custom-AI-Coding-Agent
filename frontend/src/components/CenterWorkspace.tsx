import React from 'react';
import Editor, { DiffEditor } from '@monaco-editor/react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import { X, Save, GitCompare, Code } from 'lucide-react';

export const CenterWorkspace: React.FC = () => {
  const {
    activeProject,
    openFiles,
    activeFilePath,
    gitDiff,
    closeFile,
    setActiveFilePath,
    updateFileContent,
    viewMode,
    setViewMode,
  } = useAppStore();

  const activeFile = openFiles.find((f) => f.path === activeFilePath);

  const handleSave = async () => {
    if (!activeProject || !activeFile) return;
    try {
      await api.saveFile(activeProject.id, activeFile.path, activeFile.content);
      updateFileContent(activeFile.path, activeFile.content);
    } catch (err) {
      console.error('Failed to save file', err);
    }
  };

  const getLanguage = (path: string) => {
    if (path.endsWith('.py')) return 'python';
    if (path.endsWith('.ts') || path.endsWith('.tsx')) return 'typescript';
    if (path.endsWith('.js') || path.endsWith('.jsx')) return 'javascript';
    if (path.endsWith('.json')) return 'json';
    if (path.endsWith('.md')) return 'markdown';
    if (path.endsWith('.html')) return 'html';
    if (path.endsWith('.css')) return 'css';
    return 'plaintext';
  };

  const renderDiffLines = (diffText: string) => {
    if (!diffText) return <div className="p-4 text-slate-500">No uncommitted changes detected in repository.</div>;
    return diffText.split('\n').map((line, idx) => {
      let className = 'text-slate-300 px-2 py-0.5';
      if (line.startsWith('+') && !line.startsWith('+++')) {
        className = 'text-emerald-400 bg-emerald-950/40 px-2 py-0.5';
      } else if (line.startsWith('-') && !line.startsWith('---')) {
        className = 'text-red-400 bg-red-950/40 px-2 py-0.5';
      } else if (line.startsWith('@@')) {
        className = 'text-cyan-400 font-semibold px-2 py-0.5';
      }
      return (
        <div key={idx} className={className}>
          {line || ' '}
        </div>
      );
    });
  };

  return (
    <div className="flex-1 flex flex-col h-full bg-slate-900 border-r border-slate-800">
      {/* File Tabs & Controls */}
      <div className="flex items-center justify-between bg-slate-950 border-b border-slate-800 px-2 h-10">
        <div className="flex items-center gap-1 overflow-x-auto h-full">
          {openFiles.map((file) => (
            <div
              key={file.path}
              onClick={() => {
                setActiveFilePath(file.path);
                setViewMode('editor');
              }}
              className={`flex items-center gap-2 px-3 py-1.5 text-xs rounded-t cursor-pointer border-t-2 transition-colors ${
                activeFilePath === file.path && viewMode === 'editor'
                  ? 'bg-slate-900 border-indigo-500 text-slate-100 font-medium'
                  : 'border-transparent text-slate-400 hover:text-slate-200'
              }`}
            >
              <span>{file.path.split('/').pop()}</span>
              {file.isDirty && <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />}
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
          ))}
        </div>

        <div className="flex items-center gap-2">
          {activeFile && (
            <div className="flex items-center bg-slate-900 rounded p-0.5 border border-slate-800 text-xs">
              <button
                onClick={() => setViewMode('editor')}
                className={`px-2.5 py-1 rounded transition-colors flex items-center gap-1 ${
                  viewMode === 'editor' ? 'bg-indigo-600 text-white font-medium' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Code className="w-3.5 h-3.5" />
                <span>Editor</span>
              </button>
              <button
                onClick={() => setViewMode('diff')}
                className={`px-2.5 py-1 rounded transition-colors flex items-center gap-1 ${
                  viewMode === 'diff' ? 'bg-indigo-600 text-white font-medium' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <GitCompare className="w-3.5 h-3.5" />
                <span>Full Diff</span>
              </button>
              <button
                onClick={() => setViewMode('modified_parts')}
                className={`px-2.5 py-1 rounded transition-colors flex items-center gap-1 ${
                  viewMode === 'modified_parts' ? 'bg-indigo-600 text-white font-medium' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <GitCompare className="w-3.5 h-3.5" />
                <span>Modified Parts</span>
              </button>
            </div>
          )}

          {activeFile && viewMode === 'editor' && (
            <button
              onClick={handleSave}
              disabled={!activeFile.isDirty}
              className="flex items-center gap-1 text-xs bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 px-2.5 py-1 rounded transition-colors"
            >
              <Save className="w-3.5 h-3.5" />
              <span>Save</span>
            </button>
          )}
        </div>
      </div>

      {/* Main Workspace Content */}
      <div className="flex-1 overflow-hidden relative">
        {viewMode === 'diff' ? (
          activeFile ? (
            <DiffEditor
              height="100%"
              language={getLanguage(activeFile.path)}
              theme="vs-dark"
              original={activeFile.originalContent}
              modified={activeFile.content}
              options={{
                renderSideBySide: true,
                readOnly: true,
                minimap: { enabled: false },
                fontSize: 13,
                fontFamily: 'JetBrains Mono, Fira Code, monospace',
                automaticLayout: true,
              }}
            />
          ) : (
            <div className="h-full w-full overflow-auto font-mono text-xs bg-slate-950">
              {renderDiffLines(gitDiff)}
            </div>
          )
        ) : viewMode === 'modified_parts' ? (
          activeFile ? (
            <DiffEditor
              height="100%"
              language={getLanguage(activeFile.path)}
              theme="vs-dark"
              original={activeFile.originalContent}
              modified={activeFile.content}
              options={{
                renderSideBySide: false,
                readOnly: true,
                minimap: { enabled: false },
                fontSize: 13,
                fontFamily: 'JetBrains Mono, Fira Code, monospace',
                automaticLayout: true,
              }}
            />
          ) : (
            <div className="h-full w-full overflow-auto font-mono text-xs bg-slate-950">
              {renderDiffLines(gitDiff)}
            </div>
          )
        ) : activeFile ? (
          <Editor
            height="100%"
            language={getLanguage(activeFile.path)}
            theme="vs-dark"
            value={activeFile.content}
            onChange={(val) => updateFileContent(activeFile.path, val || '')}
            options={{
              minimap: { enabled: false },
              fontSize: 13,
              fontFamily: 'JetBrains Mono, Fira Code, monospace',
              scrollBeyondLastLine: false,
              automaticLayout: true,
            }}
          />
        ) : (
          <div className="flex flex-col items-center justify-center h-full text-slate-600 gap-2">
            <Code className="w-10 h-10 stroke-[1.5]" />
            <p className="text-sm">Select a file from the explorer to view and edit</p>
          </div>
        )}
      </div>
    </div>
  );
};

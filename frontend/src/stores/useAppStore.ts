import { create } from 'zustand';
import type { Project, Session, Message, Task, FileItem, GitStatus, UsageRecord, ProviderSetting, LiveStatus } from '../types';

interface AppState {
  // Navigation
  currentView: 'dashboard' | 'workspace' | 'settings';
  setCurrentView: (view: 'dashboard' | 'workspace' | 'settings') => void;

  // Projects
  projects: Project[];
  activeProject: Project | null;
  setProjects: (projects: Project[]) => void;
  setActiveProject: (project: Project | null) => void;

  // Sessions
  sessions: Session[];
  activeSession: Session | null;
  setSessions: (sessions: Session[]) => void;
  setActiveSession: (session: Session | null) => void;

  // Active Workspace Files & Editor
  openFiles: { path: string; content: string; originalContent?: string; isDirty?: boolean }[];
  activeFilePath: string | null;
  viewMode: 'editor' | 'diff' | 'modified_parts';
  fileTree: FileItem[];
  setFileTree: (tree: FileItem[]) => void;
  openFile: (path: string, content: string, mode?: 'editor' | 'diff' | 'modified_parts', originalContent?: string) => void;
  closeFile: (path: string) => void;
  setActiveFilePath: (path: string) => void;
  setViewMode: (mode: 'editor' | 'diff' | 'modified_parts') => void;
  updateFileContent: (path: string, content: string) => void;

  // Git State
  gitStatus: GitStatus | null;
  gitDiff: string;
  setGitStatus: (status: GitStatus | null) => void;
  setGitDiff: (diff: string) => void;

  // Agent Chat & Task
  messages: Message[];
  activeTask: Task | null;
  pendingApproval: any | null;
  setMessages: (messages: Message[]) => void;
  addMessage: (msg: Message) => void;
  setActiveTask: (task: Task | null) => void;
  setPendingApproval: (approval: any | null) => void;

  // Compact progress ("Thinking...", "Reading foo.py") and tool-detail visibility
  liveStatus: LiveStatus | null;
  setLiveStatus: (status: LiveStatus | null) => void;
  showToolDetails: boolean;
  toggleToolDetails: () => void;

  // Usage & Providers
  usageRecords: UsageRecord[];
  providerSettings: ProviderSetting[];
  setUsageRecords: (records: UsageRecord[]) => void;
  setProviderSettings: (settings: ProviderSetting[]) => void;
}

export const useAppStore = create<AppState>((set) => ({
  currentView: 'dashboard',
  setCurrentView: (view) => set({ currentView: view }),

  projects: [],
  activeProject: null,
  setProjects: (projects) => set({ projects }),
  setActiveProject: (project) => set({ activeProject: project }),

  sessions: [],
  activeSession: null,
  setSessions: (sessions) => set({ sessions }),
  setActiveSession: (session) => set({ activeSession: session }),

  openFiles: [],
  activeFilePath: null,
  viewMode: 'editor',
  fileTree: [],
  setFileTree: (tree) => set({ fileTree: tree }),
  setViewMode: (mode) => set({ viewMode: mode }),
  openFile: (path, content, mode, originalContent) =>
    set((state) => {
      const exists = state.openFiles.some((f) => f.path === path);
      const orig = originalContent !== undefined ? originalContent : content;
      if (!exists) {
        return {
          openFiles: [...state.openFiles, { path, content, originalContent: orig, isDirty: false }],
          activeFilePath: path,
          ...(mode ? { viewMode: mode } : {}),
        };
      }
      return { 
        activeFilePath: path,
        ...(mode ? { viewMode: mode } : {}),
        openFiles: state.openFiles.map(f => f.path === path ? { ...f, content, ...(originalContent !== undefined ? { originalContent } : {}) } : f)
      };
    }),
  closeFile: (path) =>
    set((state) => {
      const remaining = state.openFiles.filter((f) => f.path !== path);
      const nextActive = remaining.length > 0 ? remaining[remaining.length - 1].path : null;
      return { openFiles: remaining, activeFilePath: nextActive };
    }),
  setActiveFilePath: (path) => set({ activeFilePath: path }),
  updateFileContent: (path, content) =>
    set((state) => ({
      openFiles: state.openFiles.map((f) =>
        f.path === path ? { ...f, content, isDirty: content !== f.originalContent } : f
      ),
    })),

  gitStatus: null,
  gitDiff: '',
  setGitStatus: (status) => set({ gitStatus: status }),
  setGitDiff: (diff) => set({ gitDiff: diff }),

  messages: [],
  activeTask: null,
  pendingApproval: null,
  setMessages: (messages) => set({ messages }),
  addMessage: (msg) => set((state) => ({ messages: [...state.messages, msg] })),
  setActiveTask: (task) => set({ activeTask: task }),
  setPendingApproval: (approval) => set({ pendingApproval: approval }),

  liveStatus: null,
  setLiveStatus: (status) => set({ liveStatus: status }),
  showToolDetails: false,
  toggleToolDetails: () => set((state) => ({ showToolDetails: !state.showToolDetails })),

  usageRecords: [],
  providerSettings: [],
  setUsageRecords: (records) => set({ usageRecords: records }),
  setProviderSettings: (settings) => set({ providerSettings: settings }),
}));

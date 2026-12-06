import { create } from 'zustand';
import type { Project, Session, Message, Task, FileItem, GitStatus, UsageRecord, ProviderSetting, LiveStatus, OpenFile, ViewMode, CompareBase, FileChange, PlanReview, LiveEdit, Bridge3DStatus, Model3DResult } from '../types';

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

  // Active Workspace Files & Editor (every open file is a tab with its own view mode)
  openFiles: OpenFile[];
  activeFilePath: string | null;
  fileTree: FileItem[];
  setFileTree: (tree: FileItem[]) => void;
  openFile: (path: string, content: string, mode?: ViewMode, baseContent?: string, flags?: { deleted?: boolean }) => void;
  closeFile: (path: string) => void;
  setActiveFilePath: (path: string) => void;
  setFileMode: (path: string, mode: ViewMode) => void;
  setFileCompare: (path: string, compare: CompareBase) => void;
  setGitBase: (path: string, gitBase: string | null) => void;
  invalidateGitBases: () => void;
  updateFileContent: (path: string, content: string) => void;
  markSaved: (path: string, content: string) => void;
  /** The agent wrote / edited / deleted a file: open it in the centre as a diff tab. */
  applyAgentChange: (change: FileChange) => void;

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
  /** Advanced-mode plan: under review (reviewing = true) or being worked through */
  plan: PlanReview | null;
  setPlan: (plan: PlanReview | null) => void;
  updatePlanStep: (stepNumber: number, status: string, note?: string) => void;

  // 3D modeling mode: environment status (Blender / SolidCraft) and the newest build results (preview cards)
  bridge3d: Bridge3DStatus | null;
  setBridge3d: (status: Bridge3DStatus | null) => void;
  models3d: Model3DResult[];
  addModel3d: (result: Model3DResult) => void;
  clearModels3d: () => void;

  // Edits being typed by the model right now, shown live in the chat
  liveEdits: LiveEdit[];
  upsertLiveEdit: (edit: LiveEdit) => void;
  finishLiveEdit: (callId: string, state: 'applied' | 'failed', note?: string) => void;
  clearLiveEdits: () => void;

  // Compact progress ("Thinking...", "Reading foo.py") and tool-detail visibility
  liveStatus: LiveStatus | null;
  setLiveStatus: (status: LiveStatus | null) => void;
  showToolDetails: boolean;
  toggleToolDetails: () => void;

  // Layout sidebars & panel resizing
  leftSidebarCollapsed: boolean;
  setLeftSidebarCollapsed: (collapsed: boolean) => void;
  toggleLeftSidebar: () => void;

  rightSidebarCollapsed: boolean;
  setRightSidebarCollapsed: (collapsed: boolean) => void;
  toggleRightSidebar: () => void;

  rightSidebarWidth: number;
  setRightSidebarWidth: (width: number) => void;
  // Which API key (account) is serving the agent right now + a counter that tells panels to re-read key usage
  activeAccountId: string | null;
  setActiveAccountId: (id: string | null) => void;
  accountsVersion: number;
  bumpAccounts: () => void;

  // Usage & Providers
  usageRecords: UsageRecord[];
  providerSettings: ProviderSetting[];
  setUsageRecords: (records: UsageRecord[]) => void;
  setProviderSettings: (settings: ProviderSetting[]) => void;

  // Theme
  theme: 'default' | 'graphite-dark' | 'seashore-light';
  setTheme: (theme: 'default' | 'graphite-dark' | 'seashore-light') => void;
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
  fileTree: [],
  setFileTree: (tree) => set({ fileTree: tree }),

  openFile: (path, content, mode, baseContent, flags) =>
    set((state) => {
      const existing = state.openFiles.find((f) => f.path === path);
      if (!existing) {
        const file: OpenFile = {
          path,
          content,
          savedContent: content,
          baseContent,
          isDirty: false,
          mode: mode ?? 'editor',
          gitLoaded: false,
          deleted: flags?.deleted,
        };
        return { openFiles: [...state.openFiles, file], activeFilePath: path };
      }
      return {
        activeFilePath: path,
        openFiles: state.openFiles.map((f) =>
          f.path !== path
            ? f
            : {
                ...f,
                // never overwrite what the user is typing; otherwise take the fresh disk content
                ...(f.isDirty ? {} : { content, savedContent: content }),
                ...(baseContent !== undefined ? { baseContent } : {}),
                ...(mode ? { mode } : {}),
                ...(flags?.deleted !== undefined ? { deleted: flags.deleted } : {}),
              }
        ),
      };
    }),

  closeFile: (path) =>
    set((state) => {
      const idx = state.openFiles.findIndex((f) => f.path === path);
      const remaining = state.openFiles.filter((f) => f.path !== path);
      let nextActive = state.activeFilePath;
      if (state.activeFilePath === path) {
        nextActive = remaining.length > 0 ? remaining[Math.min(idx, remaining.length - 1)].path : null;
      }
      return { openFiles: remaining, activeFilePath: nextActive };
    }),

  setActiveFilePath: (path) => set({ activeFilePath: path }),

  setFileMode: (path, mode) =>
    set((state) => ({ openFiles: state.openFiles.map((f) => (f.path === path ? { ...f, mode } : f)) })),

  setFileCompare: (path, compare) =>
    set((state) => ({ openFiles: state.openFiles.map((f) => (f.path === path ? { ...f, compare } : f)) })),

  setGitBase: (path, gitBase) =>
    set((state) => ({
      openFiles: state.openFiles.map((f) => (f.path === path ? { ...f, gitBase, gitLoaded: true } : f)),
    })),

  invalidateGitBases: () =>
    set((state) => ({ openFiles: state.openFiles.map((f) => ({ ...f, gitLoaded: false })) })),

  updateFileContent: (path, content) =>
    set((state) => ({
      openFiles: state.openFiles.map((f) =>
        f.path === path ? { ...f, content, isDirty: content !== f.savedContent } : f
      ),
    })),

  markSaved: (path, content) =>
    set((state) => ({
      openFiles: state.openFiles.map((f) => (f.path === path ? { ...f, savedContent: content, isDirty: content !== f.content } : f)),
    })),

  applyAgentChange: (c) =>
    set((state) => {
      const existing = state.openFiles.find((f) => f.path === c.path);
      // Keep the baseline from the agent's FIRST edit of this file, so several edits add up into one diff.
      const keepBase = !!existing?.agentEdited && existing.baseContent !== undefined;
      const next: OpenFile = {
        ...(existing ?? { path: c.path }),
        path: c.path,
        content: c.after,
        savedContent: c.after,
        isDirty: false,
        baseContent: keepBase ? existing!.baseContent : c.before,
        agentEdited: true,
        created: existing?.agentEdited ? existing.created && !c.deleted : c.created,
        deleted: c.deleted,
        mode: 'diff',
        compare: 'ai',
        gitLoaded: false,
      };
      return {
        openFiles: existing
          ? state.openFiles.map((f) => (f.path === c.path ? next : f))
          : [...state.openFiles, next],
        activeFilePath: c.path,
      };
    }),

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
  plan: null,
  setPlan: (plan) => set({ plan }),
  updatePlanStep: (stepNumber, status, note) =>
    set((state) =>
      state.plan
        ? {
            plan: {
              ...state.plan,
              steps: state.plan.steps.map((s) =>
                s.step_number === stepNumber ? { ...s, status: status as any, note: note ?? s.note } : s
              ),
            },
          }
        : {}
    ),

  bridge3d: null,
  setBridge3d: (status) => set({ bridge3d: status }),
  models3d: [],
  addModel3d: (result) => set((state) => ({ models3d: [...state.models3d.filter((m) => m.id !== result.id), result].slice(-12) })),
  clearModels3d: () => set({ models3d: [] }),

  liveEdits: [],
  upsertLiveEdit: (edit) =>
    set((state) => {
      // A new model reply starts: finished cards of the previous reply go away, unfinished ones stay until they resolve.
      const kept = state.liveEdits.filter((e) => e.streamId === edit.streamId || e.state === 'streaming' || e.state === 'ready');
      const i = kept.findIndex((e) => e.key === edit.key);
      if (i < 0) return { liveEdits: [...kept, edit] };
      const prev = kept[i];
      // Never let a late, throttled update overwrite a result (applied / failed) that is already known.
      const merged: LiveEdit = prev.state === 'applied' || prev.state === 'failed'
        ? { ...edit, state: prev.state, note: prev.note, streaming: false }
        : edit;
      return { liveEdits: kept.map((e, j) => (j === i ? merged : e)) };
    }),
  finishLiveEdit: (callId, state, note) =>
    set((s) => ({ liveEdits: s.liveEdits.map((e) => (e.callId === callId ? { ...e, state, note, streaming: false } : e)) })),
  clearLiveEdits: () => set({ liveEdits: [] }),

  liveStatus: null,
  setLiveStatus: (status) => set({ liveStatus: status }),
  showToolDetails: false,
  toggleToolDetails: () => set((state) => ({ showToolDetails: !state.showToolDetails })),

  leftSidebarCollapsed: false,
  setLeftSidebarCollapsed: (collapsed) => set({ leftSidebarCollapsed: collapsed }),
  toggleLeftSidebar: () => set((state) => ({ leftSidebarCollapsed: !state.leftSidebarCollapsed })),

  rightSidebarCollapsed: false,
  setRightSidebarCollapsed: (collapsed) => set({ rightSidebarCollapsed: collapsed }),
  toggleRightSidebar: () => set((state) => ({ rightSidebarCollapsed: !state.rightSidebarCollapsed })),

  rightSidebarWidth: 420,
  setRightSidebarWidth: (width) => set({ rightSidebarWidth: Math.max(300, Math.min(1000, width)) }),
  activeAccountId: null,
  setActiveAccountId: (id) => set({ activeAccountId: id }),
  accountsVersion: 0,
  bumpAccounts: () => set((state) => ({ accountsVersion: state.accountsVersion + 1 })),

  usageRecords: [],
  providerSettings: [],
  setUsageRecords: (records) => set({ usageRecords: records }),
  setProviderSettings: (settings) => set({ providerSettings: settings }),

  theme: (localStorage.getItem('relay_theme') as any) || 'default',
  setTheme: (theme) => {
    localStorage.setItem('relay_theme', theme);
    set({ theme });
  },
}));

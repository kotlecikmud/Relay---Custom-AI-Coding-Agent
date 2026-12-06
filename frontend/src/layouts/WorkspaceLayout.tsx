import React, { useEffect } from 'react';
import { toModel3dResult } from '../components/Model3DPreviews';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import { syncWorkspace } from '../utils/workspaceSync';
import { LeftSidebar } from '../components/LeftSidebar';
import { CenterWorkspace } from '../components/CenterWorkspace';
import { RightPanel } from '../components/RightPanel';
import { PanelLeftOpen, PanelRightOpen } from 'lucide-react';

export const WorkspaceLayout: React.FC = () => {
  const {
    activeProject,
    activeSession,
    setFileTree,
    setGitStatus,
    setGitDiff,
    setMessages,
    setActiveTask,
    setPendingApproval,
    setPlan,
    updatePlanStep,
    addMessage,
    setLiveStatus,
    setActiveSession,
    setSessions,
    applyAgentChange,
    upsertLiveEdit,
    finishLiveEdit,
    clearLiveEdits,
    invalidateGitBases,
    setActiveAccountId,
    bumpAccounts,
    leftSidebarCollapsed,
    toggleLeftSidebar,
    rightSidebarCollapsed,
    toggleRightSidebar,
    rightSidebarWidth,
    setRightSidebarWidth,
  } = useAppStore();

  const isResizingRef = React.useRef(false);
  const startXRef = React.useRef(0);
  const startWidthRef = React.useRef(420);

  const handleMouseDownResize = (e: React.MouseEvent) => {
    e.preventDefault();
    isResizingRef.current = true;
    startXRef.current = e.clientX;
    startWidthRef.current = rightSidebarWidth;

    const handleMouseMove = (moveEvent: MouseEvent) => {
      if (!isResizingRef.current) return;
      const delta = startXRef.current - moveEvent.clientX;
      setRightSidebarWidth(startWidthRef.current + delta);
    };

    const handleMouseUp = () => {
      isResizingRef.current = false;
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };

    window.addEventListener('mousemove', handleMouseMove);
    window.addEventListener('mouseup', handleMouseUp);
  };
  // Load project sessions, files & git status
  useEffect(() => {
    if (!activeProject) return;

    api.getSessions(activeProject.id).then(async (sessions: any[]) => {
      setSessions(sessions);
      if (sessions.length > 0) {
        if (!activeSession || !sessions.some((s) => s.id === activeSession.id)) {
          setActiveSession(sessions[0]);
        }
      } else {
        try {
          const newSess = await api.createSession(activeProject.id, {
            title: 'Main Session',
            approval_mode: 'Supervised',
          });
          setSessions([newSess]);
          setActiveSession(newSess);
        } catch (err) {
          console.error('Failed to create initial session:', err);
        }
      }
    });

    api.getFiles(activeProject.id).then((res) => {
      setFileTree(res.tree || []);
    });

    api.getGitStatus(activeProject.id).then((status) => {
      setGitStatus(status);
    });

    api.getGitDiff(activeProject.id).then((res) => {
      setGitDiff(res.diff || '');
    });
  }, [activeProject]);

  // Keep the file tree and the Git tab in step with the disk: files also change outside the agent (the user's editor, a build,
  // a git command in a terminal), so refresh when the window regains focus and every few seconds while it is visible.
  useEffect(() => {
    if (!activeProject) return;
    const projectId = activeProject.id;
    const refresh = () => {
      if (!document.hidden) syncWorkspace(projectId).catch(() => {});
    };
    const timer = window.setInterval(refresh, 4000);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [activeProject?.id]);

  // Load session history & establish SSE stream
  useEffect(() => {
    if (!activeSession) return;

    setActiveAccountId(null);
    setPlan(null);
    clearLiveEdits();
    api.getSession(activeSession.id).then((res) => {
      setMessages(res.messages || []);
      if (res.tasks && res.tasks.length > 0) {
        setActiveTask(res.tasks[0]);
      }
      // Advanced mode: bring back the plan under review / in progress after a reload
      const re = res.session?.re_state;
      const latest = res.tasks && res.tasks.length > 0 ? res.tasks[0] : null;
      if (re?.pending_plan && latest?.status === 'Awaiting plan approval') {
        setPlan({ ...re.pending_plan, reviewing: true });
      } else if (re?.plan && re.plan.length > 0) {
        setPlan({
          task_id: latest?.id,
          steps: re.plan.map((p: any) => ({ step_number: p.n, title: p.title, details: p.details, status: p.status, note: p.note })),
          requires_approval: false,
          revision: 0,
          docs: re.docs || [],
          binaries: re.binaries || [],
          digest_preview: (re.digest || '').slice(0, 1500),
          reviewing: false,
        });
      }
    });

    // Connect to Server-Sent Events stream
    const eventSource = new EventSource(`/events/${activeSession.id}`);

    eventSource.addEventListener('message', (e) => {
      const data = JSON.parse(e.data);
      addMessage({
        id: Math.random().toString(),
        session_id: activeSession.id,
        role: data.role,
        content: data.content,
        tool_calls: data.tool_calls,
        created_at: new Date().toISOString(),
      });
    });

    // Status events can arrive before the POST /messages response has set activeTask,
    // so always key off task_id and create a placeholder if the task isn't known yet.
    const applyTaskUpdate = (data: any, patch: Record<string, any>) => {
      const current = useAppStore.getState().activeTask;
      if (current && (!data.task_id || current.id === data.task_id)) {
        setActiveTask({ ...current, ...patch });
      } else if (data.task_id) {
        setActiveTask({
          id: data.task_id,
          session_id: activeSession.id,
          prompt: '',
          provider: '',
          model: '',
          iteration: 0,
          max_iterations: 0,
          ...patch,
        } as any);
      }
    };

    eventSource.addEventListener('task_error', (e) => {
      const data = JSON.parse(e.data);
      applyTaskUpdate(data, { status: 'Failed', error_message: data.error });
    });

    // One-line live status ("Thinking...", "Reading foo.py", "Quota reached on Key A - switching to Key B...")
    eventSource.addEventListener('progress', (e) => {
      const data = JSON.parse(e.data);
      setLiveStatus(data.phase === 'idle' ? null : { phase: data.phase, text: data.text });
    });

    // Key / provider handoff after quota end: switch the session indicator and leave a thin notice in the chat
    eventSource.addEventListener('provider_switched', (e) => {
      const data = JSON.parse(e.data);
      const from = data.from_label || data.from;
      const to = data.to_label || data.to;
      addMessage({
        id: `notice-${Date.now()}-${Math.random()}`,
        session_id: activeSession.id,
        role: 'notice',
        content: `Switched ${from ? `from ${from} ` : ''}to ${to}${data.reason ? ` (${data.reason})` : ''}`,
        created_at: new Date().toISOString(),
      });
      const current = useAppStore.getState().activeSession;
      if (current && current.id === activeSession.id && data.to) {
        setActiveSession({ ...current, provider: data.to });
      }
      if (data.account_id) setActiveAccountId(data.account_id);
      bumpAccounts();
    });

    // The model is typing an edit (or has just finished typing it): show it in the chat right away, before any file is written
    eventSource.addEventListener('tool_stream', (e) => {
      try {
        const d = JSON.parse(e.data);
        upsertLiveEdit({
          key: `${d.stream_id}:${d.index}`,
          streamId: d.stream_id,
          index: d.index,
          callId: d.call_id || undefined,
          name: d.name,
          filepath: d.filepath || '',
          searchBlock: d.search_block ?? undefined,
          replaceBlock: d.replace_block ?? undefined,
          content: d.content ?? undefined,
          streaming: !d.final,
          state: d.final ? 'ready' : 'streaming',
        });
      } catch {
        /* ignore a malformed event */
      }
    });
    eventSource.addEventListener('tool_failed', (e) => {
      try {
        const d = JSON.parse(e.data);
        finishLiveEdit(d.tool_call_id, 'failed', d.error);
      } catch {
        /* ignore */
      }
    });

    // The agent wrote / edited / deleted a file: open it in the centre workspace as a diff tab
    eventSource.addEventListener('file_changed', (e) => {
      applyAgentChange(JSON.parse(e.data));
    });

    // Per-key token counters: remember which API key served the call, then re-read the key list
    eventSource.addEventListener('usage_update', (e) => {
      const data = JSON.parse(e.data);
      if (data.account_id) setActiveAccountId(data.account_id);
      bumpAccounts();
    });
    ['account_rate_limited', 'account_error'].forEach((name) =>
      eventSource.addEventListener(name, () => bumpAccounts())
    );

    eventSource.addEventListener('task_status', (e) => {
      const data = JSON.parse(e.data);
      if (['Completed', 'Failed', 'Cancelled'].includes(data.status)) {
        setLiveStatus(null);
        bumpAccounts();
      }
      if (data.status === 'Cancelled') setPlan(null);
      const patch: Record<string, any> = { status: data.status };
      if (data.summary !== undefined) patch.result_summary = data.summary;
      if (data.error) patch.error_message = data.error;
      applyTaskUpdate(data, patch);
    });

    eventSource.addEventListener('approval_required', (e) => {
      const data = JSON.parse(e.data);
      setPendingApproval(data);
    });

    // Advanced mode: the proposed plan (needs review in Supervised mode) and per-step progress
    eventSource.addEventListener('plan_review', (e) => {
      const data = JSON.parse(e.data);
      setPlan({
        task_id: data.task_id,
        steps: (data.steps || []).map((s: any) => ({ ...s, status: 'pending' })),
        requires_approval: !!data.requires_approval,
        revision: data.revision || 0,
        docs: data.docs || [],
        binaries: data.binaries || [],
        digest_preview: data.digest_preview || '',
        reviewing: !!data.requires_approval,
      });
    });
    eventSource.addEventListener('plan_progress', (e) => {
      const data = JSON.parse(e.data);
      updatePlanStep(data.step_number, data.status, data.note);
    });

    eventSource.addEventListener('tool_completed', (e) => {
      // A commit moves Git HEAD, so open diffs must re-read their baseline
      try {
        const d = JSON.parse(e.data);
        if (d.tool_name === 'git_commit') invalidateGitBases();
        // 3D modeling: a build that rendered a preview becomes a thumbnail card in the chat
        const model3d = toModel3dResult(d.tool_call_id, d.tool_name, d.result);
        if (model3d) useAppStore.getState().addModel3d(model3d);
        if (d.tool_name === 'edit_file' || d.tool_name === 'write_file') {
          const mode = d.result?.match_mode;
          const note = d.result?.status === 'unchanged' ? 'no change' : mode && !String(mode).startsWith('exact') ? `matched: ${String(mode).replace(/_/g, ' ')}` : undefined;
          finishLiveEdit(d.tool_call_id, 'applied', note);
        }
      } catch {
        /* ignore malformed event */
      }
      // Refresh files and git status on tool completions
      const project = useAppStore.getState().activeProject;
      if (project) syncWorkspace(project.id).catch(() => {});
    });

    // Safety net: if an SSE event is ever missed, re-sync the task status from the server.
    const poll = window.setInterval(() => {
      const current = useAppStore.getState().activeTask;
      if (!current || !['Running', 'Created', 'Planning', 'Switching provider'].includes(current.status)) return;
      api.getSession(activeSession.id).then((res) => {
        const fresh = (res.tasks || []).find((t: any) => t.id === current.id);
        const now = useAppStore.getState().activeTask;
        if (fresh && now && now.id === fresh.id && fresh.status !== now.status) {
          setActiveTask({ ...now, ...fresh });
        }
      }).catch(() => {});
    }, 3000);

    return () => {
      window.clearInterval(poll);
      setLiveStatus(null);
      eventSource.close();
    };
  }, [activeSession?.id]);

  return (
    <div className="flex-1 flex overflow-hidden relative">
      {leftSidebarCollapsed ? (
        <div
          onClick={toggleLeftSidebar}
          className="w-10 bg-slate-950 border-r border-slate-800 flex flex-col items-center py-3 gap-3 text-slate-400 hover:text-slate-200 cursor-pointer select-none transition-colors group shrink-0"
          title="Expand Left Sidebar"
        >
          <PanelLeftOpen className="w-4 h-4 text-slate-400 group-hover:text-indigo-400" />
          <span className="text-[10px] uppercase font-semibold [writing-mode:vertical-lr] tracking-wider text-slate-500 group-hover:text-slate-300">
            Explorer
          </span>
        </div>
      ) : (
        <LeftSidebar />
      )}

      <CenterWorkspace />

      {rightSidebarCollapsed ? (
        <div
          onClick={toggleRightSidebar}
          className="w-10 bg-slate-950 border-l border-slate-800 flex flex-col items-center py-3 gap-3 text-slate-400 hover:text-slate-200 cursor-pointer select-none transition-colors group shrink-0"
          title="Expand Chat Sidebar"
        >
          <PanelRightOpen className="w-4 h-4 text-slate-400 group-hover:text-indigo-400" />
          <span className="text-[10px] uppercase font-semibold [writing-mode:vertical-lr] tracking-wider text-slate-500 group-hover:text-slate-300">
            Agent Chat
          </span>
        </div>
      ) : (
        <div className="flex h-full relative shrink-0" style={{ width: `${rightSidebarWidth}px` }}>
          <div
            onMouseDown={handleMouseDownResize}
            className="w-1.5 h-full cursor-col-resize hover:bg-indigo-500/60 bg-slate-800/60 transition-colors absolute left-0 top-0 z-10"
            title="Drag to resize chat sidebar width"
          />
          <div className="flex-1 flex flex-col h-full min-w-0">
            <RightPanel />
          </div>
        </div>
      )}
    </div>
  );
};
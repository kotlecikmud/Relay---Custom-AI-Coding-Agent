import React, { useEffect } from 'react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import { LeftSidebar } from '../components/LeftSidebar';
import { CenterWorkspace } from '../components/CenterWorkspace';
import { RightPanel } from '../components/RightPanel';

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
    addMessage,
    setLiveStatus,
    setActiveSession,
    setSessions,
    applyAgentChange,
    invalidateGitBases,
    setActiveAccountId,
    bumpAccounts,
  } = useAppStore();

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

  // Load session history & establish SSE stream
  useEffect(() => {
    if (!activeSession) return;

    setActiveAccountId(null);
    api.getSession(activeSession.id).then((res) => {
      setMessages(res.messages || []);
      if (res.tasks && res.tasks.length > 0) {
        setActiveTask(res.tasks[0]);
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
      const patch: Record<string, any> = { status: data.status };
      if (data.summary !== undefined) patch.result_summary = data.summary;
      if (data.error) patch.error_message = data.error;
      applyTaskUpdate(data, patch);
    });

    eventSource.addEventListener('approval_required', (e) => {
      const data = JSON.parse(e.data);
      setPendingApproval(data);
    });

    eventSource.addEventListener('tool_completed', (e) => {
      // A commit moves Git HEAD, so open diffs must re-read their baseline
      try {
        if (JSON.parse(e.data).tool_name === 'git_commit') invalidateGitBases();
      } catch {
        /* ignore malformed event */
      }
      // Refresh files and git status on tool completions
      if (activeProject) {
        api.getFiles(activeProject.id).then((res) => setFileTree(res.tree || []));
        api.getGitStatus(activeProject.id).then((status) => setGitStatus(status));
        api.getGitDiff(activeProject.id).then((res) => setGitDiff(res.diff || ''));
      }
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
    <div className="flex-1 flex overflow-hidden">
      <LeftSidebar />
      <CenterWorkspace />
      <RightPanel />
    </div>
  );
};

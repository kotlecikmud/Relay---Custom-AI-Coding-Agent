import React, { useState, useRef, useEffect } from 'react';
import ReactMarkdown from 'react-markdown';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import {
  Send,
  Bot,
  User,
  CheckCircle2,
  XCircle,
  Pause,
  Play,
  Square,
  Shield,
  Sparkles,
  ClipboardList,
  MessageSquare,
  FileText,
  Clock,
  ChevronRight,
  ChevronDown,
  Wrench,
  ArrowLeftRight,
  PanelRightClose,
  Terminal,
  ImagePlus,
  X,
} from 'lucide-react';import { buildChatItems, describeCall, summarizeActivity } from './chatActivity';
import type { ProviderAccountInfo, ImageAttachment, DocumentAttachment, LiveEdit } from '../types';
import { fileToDocument, isDocumentFile, formatDocSize, MAX_DOCUMENTS, DOCUMENT_ACCEPT } from '../utils/documents';
import { StepLimitField, RateDelayField } from './HeaderLimitFields';
import { fileToAttachment, toDataUrl, MAX_IMAGES } from '../utils/images';
import { PlanCard } from './PlanCard';
import { Model3DPreviews } from './Model3DPreviews';
import type { ProcessingMode, Engine3D } from '../types';

const summarizeArgs = (args: unknown): string => {
  try {
    const text = JSON.stringify(args ?? {});
    return text.length > 120 ? text.slice(0, 117) + '...' : text;
  } catch {
    return '';
  }
};

/** "Thinking" + three animated dots, shown while we wait for the AI provider. */
const ThinkingDots: React.FC = () => (
  <span className="inline-flex items-end">
    Thinking
    {[0, 1, 2].map((i) => (
      <span key={i} className="animate-bounce" style={{ animationDelay: `${i * 150}ms` }}>
        .
      </span>
    ))}
  </span>
);

/** The live status line; shows elapsed seconds after 10s so "slow" is distinguishable from "stuck". */
const LiveLine: React.FC<{ phase: string; text: string }> = ({ phase, text }) => {
  const [secs, setSecs] = useState(0);
  useEffect(() => {
    setSecs(0);
    const t = window.setInterval(() => setSecs((v) => v + 1), 1000);
    return () => window.clearInterval(t);
  }, [phase, text]);
  return (
    <div className="flex items-center gap-2 px-1.5 py-1 text-[11px] text-indigo-300" aria-live="polite">
      <span className="relative flex h-2 w-2 shrink-0">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-indigo-400 opacity-60" />
        <span className="relative inline-flex h-2 w-2 rounded-full bg-indigo-400" />
      </span>
      <span className="min-w-0 whitespace-pre-wrap break-words" title={text}>
        {phase === 'thinking' && text === 'Thinking...' ? <ThinkingDots /> : text}
      </span>
      {secs >= 10 && <span className="shrink-0 text-slate-500">· {secs}s</span>}
    </div>
  );
};

const splitLines = (text?: string): string[] => (text ? text.replace(/\r\n?/g, '\n').replace(/\n$/, '').split('\n') : []);
const MAX_LIVE_LINES = 400;

/**
 * An edit as the model types it: removed lines in red, added lines in green, growing live. It appears the moment the model
 * starts the tool call - well before the file is written - and settles into "applied" / "failed" when the tool has run.
 */
const LiveEditCard: React.FC<{ edit: LiveEdit }> = ({ edit }) => {
  const [open, setOpen] = useState(true);
  const bodyRef = useRef<HTMLDivElement>(null);
  const removed = edit.name === 'edit_file' ? splitLines(edit.searchBlock) : [];
  const added = splitLines(edit.name === 'edit_file' ? edit.replaceBlock : edit.content);
  const busy = edit.state === 'streaming' || edit.state === 'ready';

  useEffect(() => {
    if (edit.state === 'applied') setOpen(false);       // a finished edit folds up; click to look at it again
  }, [edit.state]);
  useEffect(() => {
    if (edit.state === 'streaming' && bodyRef.current) bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
  }, [edit.searchBlock, edit.replaceBlock, edit.content, edit.state]);

  const verb = edit.name === 'write_file' ? 'Writing' : 'Editing';
  const shownAdded = added.length > MAX_LIVE_LINES ? added.slice(-MAX_LIVE_LINES) : added;
  const stateColor = edit.state === 'failed' ? 'text-red-300' : edit.state === 'applied' ? 'text-emerald-300' : 'text-indigo-300';
  return (
    <div className={`rounded-md border text-[11px] ${edit.state === 'failed' ? 'border-red-500/40' : 'border-slate-800'} bg-slate-900/70`}>
      <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-1.5 px-2 py-1.5 text-left hover:bg-slate-900">
        {open ? <ChevronDown className="h-3 w-3 shrink-0 text-slate-500" /> : <ChevronRight className="h-3 w-3 shrink-0 text-slate-500" />}
        {busy ? (
          <span className="relative flex h-2 w-2 shrink-0">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-indigo-400 opacity-60" />
            <span className="relative inline-flex h-2 w-2 rounded-full bg-indigo-400" />
          </span>
        ) : edit.state === 'failed' ? (
          <XCircle className="h-3 w-3 shrink-0 text-red-400" />
        ) : (
          <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />
        )}
        <span className="min-w-0 flex-1 truncate font-mono text-slate-200" title={edit.filepath}>
          {verb} {edit.filepath || '…'}
        </span>
        <span className="shrink-0 font-mono text-[10px]">
          {removed.length > 0 && <span className="text-red-400">−{removed.length} </span>}
          <span className="text-emerald-400">+{added.length}</span>
        </span>
        <span className={`shrink-0 text-[10px] ${stateColor}`}>
          {edit.state === 'streaming' ? 'typing…' : edit.state === 'ready' ? 'applying…' : edit.state === 'applied' ? 'applied' : 'failed'}
        </span>
      </button>
      {edit.state === 'failed' && edit.note && (
        <div className="border-t border-red-500/20 px-2 py-1 text-[10.5px] text-red-300/90 whitespace-pre-wrap break-words max-h-24 overflow-y-auto">{edit.note}</div>
      )}
      {edit.state === 'applied' && edit.note && <div className="border-t border-slate-800 px-2 py-0.5 text-[10px] text-slate-500">{edit.note}</div>}
      {open && (removed.length > 0 || added.length > 0) && (
        <div ref={bodyRef} className="max-h-64 overflow-auto border-t border-slate-800 font-mono text-[10.5px] leading-snug">
          {removed.map((l, i) => (
            <div key={`r${i}`} className="whitespace-pre bg-red-500/10 px-2 text-red-200">
              <span className="select-none text-red-400/70">- </span>{l || ' '}
            </div>
          ))}
          {added.length > shownAdded.length && (
            <div className="px-2 py-0.5 text-[10px] text-slate-500">… {added.length - shownAdded.length} earlier lines not shown</div>
          )}
          {shownAdded.map((l, i) => (
            <div key={`a${i}`} className="whitespace-pre bg-emerald-500/10 px-2 text-emerald-200">
              <span className="select-none text-emerald-400/70">+ </span>{l || ' '}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

/** A whole run of tool calls collapsed into one clickable line. */
const ActivityRow: React.FC<{ calls: any[]; showDetails: boolean }> = ({ calls, showDetails }) => {
  const [open, setOpen] = useState(false);
  const expanded = open || showDetails;
  return (
    <div className="text-[11px] text-slate-500">
      <button
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-1.5 rounded px-1.5 py-1 text-left hover:bg-slate-900 hover:text-slate-300"
        title={expanded ? 'Hide steps' : 'Show steps'}
      >
        {expanded ? <ChevronDown className="h-3 w-3 shrink-0" /> : <ChevronRight className="h-3 w-3 shrink-0" />}
        <Wrench className="h-3 w-3 shrink-0 text-slate-600" />
        <span className="truncate">{summarizeActivity(calls)}</span>
      </button>
      {expanded && (
        <div className="ml-5 mt-0.5 space-y-0.5 border-l border-slate-800 pl-2">
          {calls.map((tc: any, j: number) => (
            <div
              key={tc.id || j}
              className={`font-mono text-[10.5px] text-slate-500 ${tc.name === 'run_terminal' ? 'whitespace-pre-wrap break-words' : 'break-words'}`}
              title={tc.name === 'run_terminal' ? String(tc.arguments?.command ?? '') : summarizeArgs(tc.arguments)}
            >
              {describeCall(tc)}
              {showDetails && tc.name !== 'run_terminal' && <span className="ml-1 text-slate-600">{summarizeArgs(tc.arguments)}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

export const RightPanel: React.FC = () => {
  const {
    activeSession,
    messages,
    activeTask,
    pendingApproval,
    addMessage,
    setActiveSession,
    setActiveTask,
    setPendingApproval,
    liveStatus,
    liveEdits,
    clearLiveEdits,
    showToolDetails,
    toggleToolDetails,
    activeAccountId,
    setActiveAccountId,
    accountsVersion,
    toggleRightSidebar,
  } = useAppStore();

  const [activeTab, setActiveTab] = useState<'chat' | 'notes' | 'console'>('chat');
  // The session header (AI provider, mode, API key details) can be folded away to give the chat more room.
  const [headerCollapsed, setHeaderCollapsed] = useState<boolean>(() => {
    try { return localStorage.getItem('relay.chatHeaderCollapsed') === '1'; } catch { return false; }
  });
  const toggleHeader = () => {
    setHeaderCollapsed((prev) => {
      const next = !prev;
      try { localStorage.setItem('relay.chatHeaderCollapsed', next ? '1' : '0'); } catch { /* storage unavailable: just not remembered */ }
      return next;
    });
  };
  const [consoleSearch, setConsoleSearch] = useState('');
  const [inputPrompt, setInputPrompt] = useState('');
  const [sending, setSending] = useState(false);
  const [attachments, setAttachments] = useState<ImageAttachment[]>([]);
  const [docAttachments, setDocAttachments] = useState<DocumentAttachment[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [attachError, setAttachError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [availableProviders, setAvailableProviders] = useState<string[]>(['mock']);
  const [fallbackAccounts, setFallbackAccounts] = useState<ProviderAccountInfo[]>([]);
  const [checkpoints, setCheckpoints] = useState<any[]>([]);
  const messagesEndRef = useRef<HTMLDivElement>(null);

  // 3D modeling mode: previews belong to one chat; the environment status drives the "not set up" notice
  const bridge3d = useAppStore((s) => s.bridge3d);
  const setBridge3d = useAppStore((s) => s.setBridge3d);
  const clearModels3d = useAppStore((s) => s.clearModels3d);
  const setCurrentView3d = useAppStore((s) => s.setCurrentView);
  useEffect(() => {
    clearModels3d();
  }, [activeSession?.id, clearModels3d]);
  useEffect(() => {
    if (activeSession?.mode !== '3d_modeling') return;
    let cancelled = false;
    api.get3dStatus().then((s: any) => { if (!cancelled) setBridge3d(s); }).catch(() => {});
    return () => { cancelled = true; };
  }, [activeSession?.id, activeSession?.mode, setBridge3d]);

  const consoleItems = React.useMemo(() => {
    const items: Array<{
      id: string;
      type: 'user' | 'agent' | 'tool_call' | 'tool_result' | 'system';
      title: string;
      detail?: string;
      timestamp: string;
    }> = [];

    messages.forEach((msg, idx) => {
      const ts = new Date().toLocaleTimeString();
      if (msg.role === 'user') {
        items.push({
          id: `msg-${idx}`,
          type: 'user',
          title: 'USER PROMPT',
          detail: msg.content,
          timestamp: ts,
        });
      } else if (msg.role === 'assistant') {
        if (msg.content) {
          items.push({
            id: `msg-${idx}-content`,
            type: 'agent',
            title: 'AGENT THOUGHT',
            detail: msg.content,
            timestamp: ts,
          });
        }
        if (msg.tool_calls && msg.tool_calls.length > 0) {
          msg.tool_calls.forEach((tc, tcIdx) => {
            items.push({
              id: `tc-${idx}-${tcIdx}-${tc.id || tcIdx}`,
              type: 'tool_call',
              title: `TOOL CALL: ${tc.name}`,
              detail: JSON.stringify(tc.arguments, null, 2),
              timestamp: ts,
            });
          });
        }
      } else if (msg.role === 'tool') {
        // Tool result messages carry tool_call_id, not a `name` field.
        // Resolve the display name from the assistant message that issued the call.
        const toolName = messages
          .slice(0, idx)
          .flatMap((previousMessage) => previousMessage.tool_calls || [])
          .find((toolCall) => toolCall.id === msg.tool_call_id)?.name;

        items.push({
          id: `tool-res-${idx}`,
          type: 'tool_result',
          title: `TOOL RESULT (${toolName || 'tool'})`,
          detail: msg.content,
          timestamp: ts,
        });
      }
    });

    return items;
  }, [messages]);

  const filteredConsoleItems = React.useMemo(() => {
    if (!consoleSearch.trim()) return consoleItems;
    const q = consoleSearch.toLowerCase();
    return consoleItems.filter(i => i.title.toLowerCase().includes(q) || (i.detail && i.detail.toLowerCase().includes(q)));
  }, [consoleItems, consoleSearch]);

  // Re-read per-key usage whenever the provider changes or the backend reports a call / limit event
  useEffect(() => {
    api.getFallbackQueue().then(setFallbackAccounts).catch(() => {});
  }, [activeSession?.provider, accountsVersion]);

  // The key that is actually serving the agent (reported by the backend), else the first usable key of the provider
  const sessionProvider = activeSession?.provider || availableProviders[0];
  const providerAccounts = fallbackAccounts.filter((acc) => acc.provider_name === sessionProvider);
  const currentAccount =
    fallbackAccounts.find((acc) => acc.id === activeAccountId) ??
    providerAccounts.find((acc) => acc.enabled && acc.status === 'available') ??
    providerAccounts[0];
  const quotaPercent = currentAccount?.quota_used_percent ?? null;
  const fmt = (n: number) => n.toLocaleString();

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  // Load available AI providers from Fallback Queue and auto-choose
  useEffect(() => {
    api
      .getAvailableProviders()
      .then((res) => {
        if (res?.providers && Array.isArray(res.providers)) {
          setAvailableProviders(res.providers);
          // If activeSession has no provider, or activeSession provider is not available, autochoose
          if (activeSession) {
            const current = activeSession.provider;
            if (!res.providers.includes(current) || current === 'mock') {
              if (res.first_available && res.first_available !== current) {
                handleProviderChange(res.first_available);
              }
            }
          }
        }
      })
      .catch(console.error);
  }, [activeSession?.id]);

  // Load checkpoints when task or tab changes
  useEffect(() => {
    if (activeTask?.id) {
      api
        .getTaskCheckpoints(activeTask.id)
        .then((data) => setCheckpoints(data))
        .catch(console.error);
    }
  }, [activeTask?.id, activeTab]);

  const addDocuments = async (files: File[]) => {
    if (!files.length) return;
    setAttachError(null);
    const room = MAX_DOCUMENTS - docAttachments.length;
    if (room <= 0) {
      setAttachError(`You can attach up to ${MAX_DOCUMENTS} documents.`);
      return;
    }
    const added: DocumentAttachment[] = [];
    for (const f of files.slice(0, room)) {
      try {
        const doc = await fileToDocument(f);
        if (!docAttachments.some((d) => d.name === doc.name) && !added.some((d) => d.name === doc.name)) added.push(doc);
      } catch (err: any) {
        setAttachError(err?.message || 'Could not attach that document.');
      }
    }
    if (added.length) setDocAttachments((prev) => [...prev, ...added].slice(0, MAX_DOCUMENTS));
  };

  const addFiles = async (files: File[]) => {
    const docs = files.filter(isDocumentFile);
    if (docs.length) void addDocuments(docs);
    const images = files.filter((f) => f.type.startsWith('image/'));
    if (!images.length) return;
    setAttachError(null);
    const room = MAX_IMAGES - attachments.length;
    if (room <= 0) {
      setAttachError(`You can attach up to ${MAX_IMAGES} images.`);
      return;
    }
    if (images.length > room) setAttachError(`Only ${MAX_IMAGES} images fit in one message; extra ones were skipped.`);
    const added: ImageAttachment[] = [];
    for (const f of images.slice(0, room)) {
      try {
        added.push(await fileToAttachment(f));
      } catch (err: any) {
        setAttachError(err?.message || 'Could not attach that image.');
      }
    }
    if (added.length) setAttachments((prev) => [...prev, ...added].slice(0, MAX_IMAGES));
  };

  const handlePaste = (e: React.ClipboardEvent) => {
    const files = Array.from(e.clipboardData?.files || []).filter((f) => f.type.startsWith('image/'));
    if (files.length) {
      e.preventDefault();      // a pasted screenshot is an attachment, not text
      void addFiles(files);
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    setDragOver(false);
    const files = Array.from(e.dataTransfer?.files || []).filter((f) => f.type.startsWith('image/') || isDocumentFile(f));
    if (files.length) {
      e.preventDefault();
      void addFiles(files);
    }
  };

  const handleSendMessage = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeSession || (!inputPrompt.trim() && attachments.length === 0 && docAttachments.length === 0) || sending) return;

    const promptText = inputPrompt.trim();
    const sentImages = attachments;
    const sentDocs = docAttachments;
    clearLiveEdits();
    setSending(true);
    setAttachError(null);

    try {
      const res = await api.sendMessage(activeSession.id, promptText, sentImages, sentDocs);
      setInputPrompt('');
      setAttachments([]);
      setDocAttachments([]);
      const sent = res?.message;
      addMessage(
        sent && typeof sent === 'object' && sent.role
          ? sent
          : ({ id: `local-${Date.now()}`, role: 'user', content: promptText, images: sentImages, documents: sentDocs.map(({ data: _d, ...rest }) => rest) } as any)
      );
      if (res?.task) {
        // The SSE stream may already have delivered a newer status for this task; don't overwrite it.
        const existing = useAppStore.getState().activeTask;
        if (!existing || existing.id !== res.task.id) {
          setActiveTask(res.task);
        } else {
          setActiveTask({
            ...res.task,
            status: existing.status,
            error_message: existing.error_message,
            result_summary: existing.result_summary,
          });
        }
      }
    } catch (err: any) {
      console.error('Failed to send message', err);
      setAttachError(err?.message || 'Failed to send the message.');   // the draft and images stay in the box
    } finally {
      setSending(false);
    }
  };

  // Pause / resume / stop: the button reacts at once (optimistic status); the server confirms through the event stream and the
  // status is put back if the request fails.
  const controlTask = async (action: 'pause' | 'resume' | 'cancel') => {
    const task = useAppStore.getState().activeTask;
    if (!task) return;
    const previous = task.status;
    const next = { pause: 'Paused', resume: 'Running', cancel: 'Cancelled' }[action];
    setActiveTask({ ...task, status: next } as any);
    if (action !== 'resume') useAppStore.getState().setLiveStatus(null);
    try {
      const res = await (action === 'pause' ? api.pauseTask(task.id) : action === 'resume' ? api.resumeTask(task.id) : api.cancelTask(task.id));
      if (!res.ok) {
        let detail = `Could not ${action} the task.`;
        try { detail = (await res.json())?.detail || detail; } catch { /* no body */ }
        throw new Error(detail);
      }
    } catch (err) {
      const now = useAppStore.getState().activeTask;
      if (now && now.id === task.id) setActiveTask({ ...now, status: previous } as any);
      alert(err instanceof Error ? err.message : `Could not ${action} the task.`);
    }
  };

  const handleApproval = async (decision: 'approved' | 'rejected' | 'cancelled') => {
    if (!activeTask) return;
    try {
      await api.submitApproval(activeTask.id, decision);
      setPendingApproval(null);
    } catch (err) {
      console.error('Failed to submit approval', err);
    }
  };

  const handleProviderChange = async (provider: string) => {
    if (!activeSession) return;
    try {
      const updated = await api.updateSession(activeSession.id, { provider });
      setActiveSession(updated);
      setActiveAccountId(null);
    } catch (err) {
      console.error('Failed to switch provider', err);
    }
  };

  const handleModeChange = async (mode: ProcessingMode) => {
    if (!activeSession) return;
    try {
      // Advanced mode runs long, document-driven jobs: switching to it also lifts the step limit (the user can turn it back on)
      const patch: Record<string, any> = { mode };
      if (mode === 'advanced' && !activeSession.unlimited_steps) patch.unlimited_steps = true;
      const updated = await api.updateSession(activeSession.id, patch);
      setActiveSession(updated);
    } catch (err) {
      console.error('Failed to change mode', err);
    }
  };

  const handleEngine3dChange = async (engine: Engine3D) => {
    if (!activeSession) return;
    try {
      setActiveSession(await api.updateSession(activeSession.id, { active_3d_engine: engine }));
    } catch (err) {
      console.error('Failed to change the 3D engine', err);
    }
  };

  const handleApprovalModeChange = async (mode: 'Supervised' | 'Autonomous') => {
    if (!activeSession) return;
    try {
      const updated = await api.updateSession(activeSession.id, { approval_mode: mode });
      setActiveSession(updated);
    } catch (err) {
      console.error('Failed to change approval mode', err);
    }
  };

  const chatItems = React.useMemo(() => buildChatItems(messages), [messages]);
  // Show the live line while the agent is working; fall back to "Thinking..." before the first event arrives.
  const agentBusy = !!activeTask && ['Created', 'Planning', 'Running', 'Switching provider'].includes(activeTask.status);
  const live = pendingApproval ? null : agentBusy || sending ? liveStatus ?? { phase: 'thinking', text: 'Thinking...' } : null;

  const latestCheckpoint = checkpoints.length > 0 ? checkpoints[0] : null;
  const progressNotes = latestCheckpoint?.state_snapshot?.progress_notes;

  return (
    <div className="flex-1 flex flex-col h-full text-slate-100 bg-slate-950">
      {/* Session Controls Header */}
      <div className="p-3 border-b border-slate-800 bg-slate-900/60 space-y-2">
        <div className="flex items-center justify-between">
          <button
            type="button"
            onClick={toggleHeader}
            aria-expanded={!headerCollapsed}
            title={headerCollapsed ? 'Show provider, mode and API key details' : 'Hide provider, mode and API key details'}
            className="flex items-center gap-1.5 min-w-0 text-xs font-semibold text-slate-200 hover:text-white rounded transition-colors"
          >
            {headerCollapsed ? <ChevronRight className="w-3.5 h-3.5 text-slate-400 shrink-0" /> : <ChevronDown className="w-3.5 h-3.5 text-slate-400 shrink-0" />}
            <Bot className="w-4 h-4 text-indigo-400 shrink-0" />
            <span className="shrink-0">Autonomous Agent</span>
            {headerCollapsed && (
              <span className="font-normal text-[10px] text-slate-500 truncate">
                {[
                  activeSession?.provider,
                  activeSession?.mode === '3d_modeling' ? '3D Modeling' : activeSession?.mode === 'advanced' ? 'Advanced' : 'Standard',
                  currentAccount?.label,
                ].filter(Boolean).join(' · ')}
              </span>
            )}
          </button>

          <div className="flex items-center gap-2">
            {activeSession?.provider === 'mock' && (
              <span className="text-[10px] bg-amber-500/20 text-amber-300 border border-amber-500/30 px-2 py-0.5 rounded-full flex items-center gap-1">
                <Sparkles className="w-2.5 h-2.5" /> Simulation Mode
              </span>
            )}
            <button
              onClick={toggleRightSidebar}
              className="p-1 hover:bg-slate-800 rounded text-slate-400 hover:text-white transition-colors"
              title="Collapse Chat Sidebar"
            >
              <PanelRightClose className="w-4 h-4" />
            </button>
          </div>
        </div>

        {!headerCollapsed && (
          <>
        <div className="grid grid-cols-2 gap-2 text-xs">
          <div>
            <label className="text-[10px] uppercase font-semibold text-slate-500 block mb-0.5">AI Provider</label>
            <select
              value={activeSession?.provider || availableProviders[0] || 'mock'}
              onChange={(e) => handleProviderChange(e.target.value)}
              className="w-full bg-slate-900 border border-slate-800 rounded px-2 py-1 text-slate-200 text-xs focus:outline-none capitalize"
            >
              {availableProviders.map((p) => {
                const labelMap: Record<string, string> = {
                  mock: 'Mock Engine',
                  anthropic: 'Anthropic Claude',
                  gemini: 'Google Gemini',
                  groq: 'Groq',
                  openai: 'OpenAI ChatGPT',
                  local_qwen: 'Local Qwen (Ollama)',
                  vllm: 'vLLM',
                  lmstudio: 'LM Studio',
                };
                return (
                  <option key={p} value={p}>
                    {labelMap[p] || p}
                  </option>
                );
              })}
            </select>
          </div>

          <div>
            <label className="text-[10px] uppercase font-semibold text-slate-500 block mb-0.5">Execution Safety</label>
            <select
              value={activeSession?.approval_mode || 'Supervised'}
              onChange={(e) => handleApprovalModeChange(e.target.value as any)}
              className="w-full bg-slate-900 border border-slate-800 rounded px-2 py-1 text-slate-200 text-xs focus:outline-none"
            >
              <option value="Supervised">Supervised (Approve)</option>
              <option value="Autonomous">Autonomous</option>
            </select>
          </div>

          <div>
            <label className="text-[10px] uppercase font-semibold text-slate-500 block mb-0.5">Mode</label>
            <select
              value={activeSession?.mode || 'standard'}
              onChange={(e) => handleModeChange(e.target.value as any)}
              className="w-full bg-slate-900 border border-slate-800 rounded px-2 py-1 text-slate-200 text-xs focus:outline-none"
              title="Advanced: drop a TXT / MD / PDF specification onto the chat; Relay plans the work with you, then builds the project or analyses source code and binaries (Ghidra / REA). 3D Modeling: build CAD parts (SolidCraft) and meshes / scenes (Blender) from text and reference pictures; set it up in Settings -> 3D Modeling"
            >
              <option value="standard">Standard</option>
              <option value="advanced">Advanced</option>
              <option value="3d_modeling">3D Modeling</option>
            </select>
          </div>

          {activeSession?.mode === '3d_modeling' && (
            <div>
              <label className="text-[10px] uppercase font-semibold text-slate-500 block mb-0.5">3D engine</label>
              <select
                value={activeSession?.active_3d_engine || 'auto'}
                onChange={(e) => handleEngine3dChange(e.target.value as Engine3D)}
                className="w-full bg-slate-900 border border-slate-800 rounded px-2 py-1 text-slate-200 text-xs focus:outline-none"
                title="Auto: the agent picks (SolidCraft for mechanical parts with exact dimensions, Blender for organic shapes and scenes)"
              >
                <option value="auto">Auto</option>
                <option value="solidcraft">SolidCraft (CAD)</option>
                <option value="blender">Blender (mesh)</option>
              </select>
            </div>
          )}

          {activeSession && <StepLimitField session={activeSession} onUpdated={setActiveSession} />}
        </div>

        {currentAccount && (
          <div className="bg-slate-900/90 border border-slate-800/80 rounded px-2.5 py-1.5 text-xs space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[10px] uppercase font-semibold text-slate-500">Active API Key</span>
              <div className="flex items-center gap-1.5">
                <span className="text-indigo-300 font-mono text-[11px] truncate max-w-[150px]" title={currentAccount.label}>
                  🔑 {currentAccount.label}
                </span>
                <button
                  onClick={() => useAppStore.getState().setCurrentView('settings')}
                  className="text-[10px] text-slate-400 hover:text-white bg-slate-800 hover:bg-slate-700 px-1 py-0.5 rounded transition-colors"
                  title="Go to settings for this API key"
                >
                  ⚙️
                </button>
              </div>
            </div>
            {currentAccount.default_model && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10px] text-slate-500">Model</span>
                <span className="font-mono text-[10.5px] text-slate-300 truncate max-w-[220px]" title={currentAccount.default_model}>
                  {currentAccount.default_model}
                </span>
              </div>
            )}
            <RateDelayField account={currentAccount} onSaved={() => useAppStore.getState().bumpAccounts()} />
            <div className="flex items-center justify-between gap-2">
              <span className="text-[10px] text-slate-500">Tokens used (this key)</span>
              <span
                className="font-mono text-[11px] text-slate-200"
                title={`${fmt(currentAccount.prompt_tokens)} prompt + ${fmt(currentAccount.completion_tokens)} completion, ${fmt(currentAccount.requests)} requests`}
              >
                {fmt(currentAccount.tokens_used)} <span className="text-slate-500">· {fmt(currentAccount.tokens_24h)} in 24h</span>
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[10px] text-slate-400 font-medium">Key limit used</span>
              {quotaPercent !== null ? (
                <div className="flex items-center gap-2" title={currentAccount.quota_basis || ''}>
                  <div className="w-24 bg-slate-950 h-1.5 rounded-full overflow-hidden border border-slate-800">
                    <div
                      className={`h-full rounded-full ${quotaPercent > 85 ? 'bg-red-500' : quotaPercent > 60 ? 'bg-amber-500' : 'bg-indigo-500'}`}
                      style={{ width: `${quotaPercent}%` }}
                    />
                  </div>
                  <span className="text-[10px] font-mono text-slate-300">{quotaPercent}%</span>
                </div>
              ) : (
                <span className="text-[10px] text-slate-500" title="The provider has not reported a limit for this key yet">
                  limit not reported yet
                </span>
              )}
            </div>
            {currentAccount.quota_basis && quotaPercent !== null && (
              <div className="text-[10px] text-slate-500 text-right">{currentAccount.quota_basis}</div>
            )}
            {currentAccount.request_token_limit ? (
              <div className="text-[10px] text-amber-400/80 text-right">
                max {fmt(currentAccount.request_token_limit)} tokens per request - context is shortened to fit
              </div>
            ) : null}
          </div>
        )}
          </>
        )}

        {/* Task Status Bar if Active */}
        {activeTask && (
          <div className="flex items-center justify-between pt-1 text-xs">
            <span className="text-[11px] text-slate-400 flex items-center gap-1">
              Task Status:
              <span
                className={`font-semibold cursor-help transition-colors ${
                  activeTask.status === 'Failed'
                    ? 'text-red-400 underline decoration-dotted underline-offset-2'
                    : 'text-indigo-400'
                }`}
                title={
                  activeTask.status === 'Failed'
                    ? activeTask.error_message || 'Task failed due to API or tool execution error'
                    : undefined
                }
              >
                {activeTask.status}
              </span>
            </span>
            <div className="flex items-center gap-1">
              {activeTask.status === 'Running' && (
                <button
                  onClick={() => controlTask('pause')}
                  className="p-1 hover:bg-slate-800 rounded text-slate-400 hover:text-white"
                  title="Pause Task"
                >
                  <Pause className="w-3.5 h-3.5" />
                </button>
              )}
              {activeTask.status === 'Paused' && (
                <button
                  onClick={() => controlTask('resume')}
                  className="p-1 hover:bg-slate-800 rounded text-slate-400 hover:text-white"
                  title="Resume Task"
                >
                  <Play className="w-3.5 h-3.5" />
                </button>
              )}
              {['Running', 'Paused', 'Awaiting approval', 'Awaiting plan approval', 'Planning'].includes(activeTask.status) && (
                <button
                  onClick={() => controlTask('cancel')}
                  className="p-1 hover:bg-slate-800 rounded text-slate-400 hover:text-red-400"
                  title="Cancel Task"
                >
                  <Square className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        )}

        {/* Right Panel Tabs: Chat vs Progress/Notes vs Console */}
        <div className="flex border-t border-slate-800 pt-2 text-xs gap-1">
          <button
            onClick={() => setActiveTab('chat')}
            className={`flex-1 py-1 text-center font-medium rounded-lg flex items-center justify-center gap-1.5 transition-colors ${
              activeTab === 'chat' ? 'bg-indigo-600/30 text-indigo-300' : 'text-slate-400 hover:text-white'
            }`}
          >
            <MessageSquare className="w-3.5 h-3.5" /> Chat
          </button>
          <button
            onClick={() => setActiveTab('notes')}
            className={`flex-1 py-1 text-center font-medium rounded-lg flex items-center justify-center gap-1.5 transition-colors ${
              activeTab === 'notes' ? 'bg-indigo-600/30 text-indigo-300' : 'text-slate-400 hover:text-white'
            }`}
          >
            <ClipboardList className="w-3.5 h-3.5" /> Notes
          </button>
          <button
            onClick={() => setActiveTab('console')}
            className={`flex-1 py-1 text-center font-medium rounded-lg flex items-center justify-center gap-1.5 transition-colors ${
              activeTab === 'console' ? 'bg-indigo-600/30 text-indigo-300' : 'text-slate-400 hover:text-white'
            }`}
          >
            <Terminal className="w-3.5 h-3.5" /> Console
          </button>
          <button
            onClick={toggleToolDetails}
            className={`px-2 py-1 rounded-lg flex items-center gap-1 text-[10px] transition-colors ${
              showToolDetails ? 'bg-slate-800 text-slate-200' : 'text-slate-500 hover:text-slate-300'
            }`}
            title="Show every tool call in the chat (hidden by default)"
          >
            <Wrench className="w-3 h-3" /> Details
          </button>
        </div>
      </div>

      {/* Tab 3: Console View */}
      {activeTab === 'console' && (
        <div className="flex-1 flex flex-col min-h-0 bg-slate-950 p-3 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <input
              type="text"
              placeholder="Filter console log..."
              value={consoleSearch}
              onChange={(e) => setConsoleSearch(e.target.value)}
              className="flex-1 bg-slate-900 border border-slate-800 rounded px-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-indigo-500 font-mono"
            />
            <button
              onClick={() => {
                const fullText = filteredConsoleItems.map(i => `[${i.timestamp}] ${i.title}\n${i.detail || ''}`).join('\n\n');
                navigator.clipboard.writeText(fullText);
              }}
              className="px-2.5 py-1.5 bg-slate-900 hover:bg-slate-800 border border-slate-800 rounded text-xs text-slate-300 transition-colors shrink-0"
              title="Copy Console Logs"
            >
              Copy
            </button>
          </div>

          <div className="flex-1 overflow-y-auto space-y-2 pr-1 font-mono text-[11px]">
            {filteredConsoleItems.length === 0 ? (
              <div className="text-center text-slate-500 py-12 text-xs">
                No console activity recorded yet.
              </div>
            ) : (
              filteredConsoleItems.map((item) => (
                <div
                  key={item.id}
                  className={`p-2.5 rounded border ${
                    item.type === 'tool_call'
                      ? 'bg-amber-950/20 border-amber-800/40 text-amber-200'
                      : item.type === 'tool_result'
                      ? 'bg-emerald-950/20 border-emerald-800/40 text-emerald-200'
                      : item.type === 'user'
                      ? 'bg-indigo-950/30 border-indigo-800/40 text-indigo-200'
                      : 'bg-slate-900/60 border-slate-800 text-slate-300'
                  }`}
                >
                  <div className="flex items-center justify-between text-[10px] opacity-75 mb-1 pb-1 border-b border-white/5">
                    <span className="font-semibold tracking-wide">{item.title}</span>
                    <span>{item.timestamp}</span>
                  </div>
                  {item.detail && (
                    <pre className="whitespace-pre-wrap break-all overflow-x-auto text-[11px] leading-relaxed text-slate-200">
                      {item.detail}
                    </pre>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {/* Tab 1: Chat View */}
      {activeTab === 'chat' && (
        <div className="flex-1 flex flex-col min-h-0">
          <div className="flex-1 overflow-y-auto p-3 space-y-3">
            {chatItems.map((item) => {
              if (item.kind === 'notice') {
                return (
                  <div key={item.key} className="flex items-center gap-1.5 px-1.5 text-[11px] text-amber-300/80">
                    <ArrowLeftRight className="h-3 w-3 shrink-0" />
                    <span className="truncate" title={item.text}>{item.text}</span>
                  </div>
                );
              }
              if (item.kind === 'activity') {
                return <ActivityRow key={item.key} calls={item.calls} showDetails={showToolDetails} />;
              }
              const msg: any = item.msg;
              return (
                <div
                  key={item.key}
                  className={`p-3 rounded-lg text-xs leading-relaxed ${
                    msg.role === 'user'
                      ? 'bg-indigo-600/20 border border-indigo-500/30 text-slate-100 ml-4'
                      : 'bg-slate-900/80 border border-slate-800/80 text-slate-200 mr-2'
                  }`}
                >
                  <div className="flex items-center gap-1.5 mb-1.5 text-[10px] uppercase font-semibold text-slate-500">
                    {msg.role === 'user' ? (
                      <>
                        <User className="w-3 h-3 text-indigo-400" /> You
                      </>
                    ) : (
                      <>
                        <Bot className="w-3 h-3 text-indigo-400" /> Agent
                      </>
                    )}
                  </div>
                  {msg.role === 'user' && Array.isArray(msg.images) && msg.images.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 mb-2">
                      {msg.images.map((im: ImageAttachment, i: number) => (
                        <a key={i} href={toDataUrl(im)} target="_blank" rel="noreferrer" title={im.name || 'attached image'}>
                          <img src={toDataUrl(im)} alt={im.name || 'attached image'} className="max-h-32 max-w-[10rem] rounded border border-slate-700 object-cover" />
                        </a>
                      ))}
                    </div>
                  )}
                  {msg.role === 'user' && Array.isArray(msg.documents) && msg.documents.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 mb-2">
                      {msg.documents.map((d: DocumentAttachment, i: number) => (
                        <span key={i} className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] text-slate-300">
                          <FileText className="w-3 h-3 text-indigo-400" /> {d.name}
                          {formatDocSize(d) && <span className="text-slate-500">· {formatDocSize(d)}</span>}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="prose prose-invert prose-xs max-w-none break-words">
                    <ReactMarkdown>{msg.content}</ReactMarkdown>
                  </div>
                </div>
              );
            })}

            {/* Edits as the model types them (before the file is written) */}
            {liveEdits.map((edit) => (
              <LiveEditCard key={edit.key} edit={edit} />
            ))}

            {/* Live one-line status: "Thinking...", "Reading foo.py", "Quota reached on ... switching ..." */}
            {live && <LiveLine phase={live.phase} text={live.text} />}

            {/* 3D modeling mode: rendered previews of what the agent just built */}
            {activeSession?.mode === '3d_modeling' && bridge3d && (!bridge3d.config?.enabled || !bridge3d.ready) && (
              <div className="rounded-lg border border-amber-700/60 bg-amber-950/20 p-2.5 text-[11px] text-amber-200 space-y-1">
                <div className="font-semibold">3D Modeling is not ready</div>
                <div>
                  {!bridge3d.config?.enabled
                    ? 'The 3D tools are switched off, so the agent cannot build anything yet.'
                    : 'Neither SolidCraft nor Blender was found on the machine that runs Relay.'}
                </div>
                <button onClick={() => setCurrentView3d('settings')} className="underline text-amber-100 hover:text-white">Open Settings → 3D Modeling</button>
              </div>
            )}
            {activeSession?.mode === '3d_modeling' && <Model3DPreviews />}

            {/* Advanced-mode plan: review before the work starts, then a progress tracker */}
            <PlanCard />

            {/* Approval Modal Box if Pending */}
            {pendingApproval && (
              <div className="p-3 bg-amber-950/40 border border-amber-600/50 rounded-lg text-xs space-y-2">
                <div className="flex items-center gap-1.5 text-amber-300 font-semibold">
                  <Shield className="w-4 h-4" /> Action Approval Requested
                </div>
                <p className="text-slate-300">
                  The agent requests permission to execute <span className="font-mono text-amber-200">{pendingApproval.tool_name}</span>.
                </p>
                <pre className="bg-slate-950 p-2 rounded text-[11px] font-mono overflow-x-auto text-slate-300">
                  {JSON.stringify(pendingApproval.parameters, null, 2)}
                </pre>
                <div className="flex gap-2 pt-1">
                  <button
                    onClick={() => handleApproval('approved')}
                    className="flex-1 bg-emerald-600 hover:bg-emerald-500 text-white font-medium py-1.5 rounded flex items-center justify-center gap-1 text-xs"
                  >
                    <CheckCircle2 className="w-3.5 h-3.5" /> Approve
                  </button>
                  <button
                    onClick={() => handleApproval('rejected')}
                    className="flex-1 bg-red-600 hover:bg-red-500 text-white font-medium py-1.5 rounded flex items-center justify-center gap-1 text-xs"
                  >
                    <XCircle className="w-3.5 h-3.5" /> Reject
                  </button>
                </div>
              </div>
            )}

            <div ref={messagesEndRef} />
          </div>

          {/* Input Form */}
          <form
            onSubmit={handleSendMessage}
            onDragOver={(e) => { if (e.dataTransfer?.types?.includes('Files')) { e.preventDefault(); setDragOver(true); } }}
            onDragLeave={() => setDragOver(false)}
            onDrop={handleDrop}
            className={`p-3 border-t border-slate-800 bg-slate-900/40 ${dragOver ? 'ring-2 ring-inset ring-indigo-500/70 bg-indigo-950/30' : ''}`}
          >
            {dragOver && <p className="text-[11px] text-indigo-300 mb-1.5">Drop TXT / MD / PDF documents or images here</p>}
            {docAttachments.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mb-2">
                {docAttachments.map((d, i) => (
                  <span key={d.name} className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 pl-2 pr-1 py-1 text-[10px] text-slate-300">
                    <FileText className="w-3 h-3 text-indigo-400" /> {d.name}
                    <button type="button" onClick={() => setDocAttachments((prev) => prev.filter((_, j) => j !== i))} className="text-slate-500 hover:text-white" title="Remove document">
                      <X className="w-3 h-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-2 mb-2">
                {attachments.map((im, i) => (
                  <div key={i} className="relative group">
                    <img src={toDataUrl(im)} alt={im.name || 'attachment'} className="h-14 w-14 object-cover rounded border border-slate-700" />
                    <button
                      type="button"
                      onClick={() => setAttachments((prev) => prev.filter((_, j) => j !== i))}
                      className="absolute -top-1.5 -right-1.5 bg-slate-800 border border-slate-600 text-slate-300 hover:text-white rounded-full p-0.5"
                      title="Remove image"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}
            {attachError && <p className="text-[11px] text-amber-400 mb-1.5">{attachError}</p>}
            <input
              ref={fileInputRef}
              type="file"
              accept={`image/png,image/jpeg,image/webp,image/gif,${DOCUMENT_ACCEPT}`}
              multiple
              className="hidden"
              onChange={(e) => {
                void addFiles(Array.from(e.target.files || []));
                e.target.value = '';
              }}
            />
            <div className="relative">
              <textarea
                rows={3}
                value={inputPrompt}
                onChange={(e) => setInputPrompt(e.target.value)}
                onPaste={handlePaste}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    handleSendMessage(e);
                  }
                }}
                placeholder="Assign development task, ask to refactor, run tests, or modify code..."
                className="w-full bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 pr-16 text-xs text-slate-100 placeholder-slate-500 focus:outline-none focus:border-indigo-500 resize-none"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={attachments.length >= MAX_IMAGES && docAttachments.length >= MAX_DOCUMENTS}
                title="Attach images or documents (TXT / MD / PDF) - or drop them anywhere on the message box"
                className="absolute right-9 bottom-3.5 text-slate-400 hover:text-slate-200 disabled:opacity-40 p-1"
              >
                <ImagePlus className="w-4 h-4" />
              </button>
              <button
                type="submit"
                disabled={(!inputPrompt.trim() && attachments.length === 0 && docAttachments.length === 0) || sending}
                className="absolute right-2.5 bottom-3.5 text-indigo-400 hover:text-indigo-300 disabled:opacity-40 p-1"
              >
                <Send className="w-4 h-4" />
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Tab 2: Progress & Notes View */}
      {activeTab === 'notes' && (
        <div className="flex-1 overflow-y-auto p-4 space-y-4 text-xs">
          {progressNotes ? (
            <div className="space-y-4">
              <div className="p-3 bg-slate-900/60 border border-slate-800 rounded-xl space-y-1">
                <span className="text-[10px] uppercase font-semibold text-indigo-400 tracking-wider">
                  Primary Objective
                </span>
                <p className="text-slate-200 font-medium">{progressNotes.main_goal}</p>
              </div>

              {progressNotes.agent_thoughts && (
                <div className="p-3 bg-slate-900/60 border border-slate-800 rounded-xl space-y-1">
                  <span className="text-[10px] uppercase font-semibold text-cyan-400 tracking-wider">
                    Agent Self-Notes & Reasoning
                  </span>
                  <p className="text-slate-300 font-mono text-[11px] whitespace-pre-wrap">{progressNotes.agent_thoughts}</p>
                </div>
              )}

              {progressNotes.hypothesis && (
                <div className="p-3 bg-slate-900/60 border border-slate-800 rounded-xl space-y-1">
                  <span className="text-[10px] uppercase font-semibold text-purple-400 tracking-wider">
                    Current Hypothesis
                  </span>
                  <p className="text-slate-300 text-[11px]">{progressNotes.hypothesis}</p>
                </div>
              )}

              <div className="p-3 bg-slate-900/60 border border-slate-800 rounded-xl space-y-1">
                <span className="text-[10px] uppercase font-semibold text-emerald-400 tracking-wider">
                  Current Subtask
                </span>
                <p className="text-slate-300">{progressNotes.current_subtask}</p>
              </div>

              {progressNotes.files_touched && progressNotes.files_touched.length > 0 && (
                <div className="p-3 bg-slate-900/60 border border-slate-800 rounded-xl space-y-2">
                  <span className="text-[10px] uppercase font-semibold text-slate-400 tracking-wider">
                    Files Modified During Task ({progressNotes.files_touched.length})
                  </span>
                  <div className="space-y-1">
                    {progressNotes.files_touched.map((f: string) => (
                      <div key={f} className="flex items-center gap-1.5 font-mono text-[11px] text-amber-300">
                        <FileText className="w-3 h-3 text-slate-500 shrink-0" />
                        <span className="truncate">{f}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Chronological Checkpoint History */}
              <div className="space-y-2">
                <span className="text-[10px] uppercase font-semibold text-slate-500 tracking-wider">
                  Checkpoint History ({checkpoints.length})
                </span>
                <div className="space-y-2">
                  {checkpoints.map((chk: any) => (
                    <div
                      key={chk.id}
                      className="p-3 bg-slate-900/40 border border-slate-800 rounded-xl space-y-1"
                    >
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="font-semibold text-indigo-300">Step {chk.step_number}</span>
                        <span className="text-slate-500 flex items-center gap-1 font-mono text-[10px]">
                          <Clock className="w-3 h-3" />
                          {chk.created_at ? new Date(chk.created_at).toLocaleTimeString() : ''}
                        </span>
                      </div>
                      <p className="text-slate-300 text-[11px]">{chk.description}</p>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="text-center py-12 text-slate-500">
              <ClipboardList className="w-8 h-8 mx-auto text-slate-600 mb-2" />
              <p>No task notes or checkpoints yet.</p>
              <p className="text-[11px] text-slate-600 mt-1">
                The agent continuously compiles progress notes and checkpoints as tasks run.
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

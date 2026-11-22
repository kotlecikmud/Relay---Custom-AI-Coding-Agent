import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Circle,
  ListChecks,
  Loader2,
  MinusCircle,
  Plus,
  Trash2,
  XCircle,
  FileText,
  Binary,
} from 'lucide-react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import type { PlanStep } from '../types';

const stepText = (s: PlanStep) => (s.details ? `${s.title} - ${s.details}` : s.title);

const StatusIcon: React.FC<{ status?: PlanStep['status'] }> = ({ status }) => {
  switch (status) {
    case 'completed':
      return <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />;
    case 'in_progress':
      return <Loader2 className="w-3.5 h-3.5 text-indigo-300 shrink-0 mt-0.5 animate-spin" />;
    case 'failed':
      return <XCircle className="w-3.5 h-3.5 text-red-400 shrink-0 mt-0.5" />;
    case 'skipped':
      return <MinusCircle className="w-3.5 h-3.5 text-slate-500 shrink-0 mt-0.5" />;
    default:
      return <Circle className="w-3.5 h-3.5 text-slate-600 shrink-0 mt-0.5" />;
  }
};

/**
 * Reverse-engineering plan.
 *  - Supervised: the user reviews the proposed plan (edit / delete / add steps, comment for a revision) and approves it.
 *  - Autonomous or after approval: a progress tracker the agent updates while it works.
 */
export const PlanCard: React.FC = () => {
  const { plan, setPlan, activeTask } = useAppStore();
  const [drafts, setDrafts] = useState<string[]>([]);
  const [comments, setComments] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showDigest, setShowDigest] = useState(false);

  const reviewing = !!plan?.reviewing && plan.requires_approval;

  // A new proposal (first plan or a revision) replaces the drafts
  useEffect(() => {
    if (plan) setDrafts(plan.steps.map(stepText));
    setComments('');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [plan?.revision, plan?.reviewing, plan?.steps.length]);

  if (!plan) return null;
  const taskId = plan.task_id || activeTask?.id;
  const done = plan.steps.filter((s) => s.status === 'completed' || s.status === 'skipped').length;
  const edited = drafts.join('\n') !== plan.steps.map(stepText).join('\n');

  const send = async (decision: 'approved' | 'revise' | 'cancelled') => {
    if (!taskId) return;
    setBusy(true);
    setError(null);
    try {
      const cleaned = drafts.map((d) => d.trim()).filter(Boolean);
      if (decision === 'approved') {
        await api.submitPlanDecision(taskId, { decision, steps: edited ? cleaned : undefined });
        setPlan({
          ...plan,
          reviewing: false,
          steps: edited
            ? cleaned.map((t, i) => ({ step_number: i + 1, title: t.split(' - ')[0], details: t.split(' - ').slice(1).join(' - '), status: 'pending' }))
            : plan.steps,
        });
      } else if (decision === 'revise') {
        const withEdits = edited ? `${comments}\n\nMy edited version of the steps:\n${cleaned.map((t, i) => `${i + 1}. ${t}`).join('\n')}` : comments;
        await api.submitPlanDecision(taskId, { decision, comments: withEdits });
        setPlan({ ...plan, reviewing: false });
      } else {
        await api.submitPlanDecision(taskId, { decision });
        setPlan(null);
      }
    } catch (e: any) {
      setError(e?.message || 'Could not send your decision');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="p-3 bg-indigo-950/30 border border-indigo-600/40 rounded-lg text-xs space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-indigo-300 font-semibold">
          <ListChecks className="w-4 h-4" />
          {reviewing ? 'Review the research plan' : 'Research plan'}
          {plan.revision > 0 && <span className="text-[10px] text-slate-400 font-normal">revision {plan.revision}</span>}
        </div>
        {!reviewing && (
          <span className="text-[10px] text-slate-400">
            {done}/{plan.steps.length} done
          </span>
        )}
      </div>

      {(plan.docs.length > 0 || plan.binaries.length > 0) && (
        <div className="space-y-0.5 text-[11px] text-slate-400">
          {plan.docs.length > 0 && (
            <div className="flex items-start gap-1.5">
              <FileText className="w-3 h-3 mt-0.5 shrink-0" />
              <span className="break-all">{plan.docs.join(', ')}</span>
            </div>
          )}
          {plan.binaries.length > 0 && (
            <div className="flex items-start gap-1.5">
              <Binary className="w-3 h-3 mt-0.5 shrink-0" />
              <span className="break-all">{plan.binaries.slice(0, 6).join(', ')}{plan.binaries.length > 6 ? ` +${plan.binaries.length - 6} more` : ''}</span>
            </div>
          )}
        </div>
      )}

      {plan.digest_preview && (
        <div>
          <button className="text-[11px] text-indigo-300 hover:text-indigo-200 underline-offset-2 hover:underline" onClick={() => setShowDigest((v) => !v)}>
            {showDigest ? 'Hide' : 'Show'} what I understood from the documentation
          </button>
          {showDigest && (
            <pre className="mt-1 bg-slate-950 p-2 rounded text-[11px] text-slate-300 whitespace-pre-wrap max-h-48 overflow-y-auto">{plan.digest_preview}</pre>
          )}
        </div>
      )}

      {reviewing ? (
        <>
          <p className="text-slate-400">
            Edit, delete or add steps, or leave a comment and I will revise the plan. Nothing runs until you approve.
          </p>
          <div className="space-y-1.5">
            {drafts.map((d, i) => (
              <div key={i} className="flex items-start gap-1.5">
                <span className="text-slate-500 w-4 text-right mt-1.5 shrink-0">{i + 1}.</span>
                <textarea
                  value={d}
                  rows={Math.min(5, Math.max(2, Math.ceil(d.length / 48)))}
                  onChange={(e) => setDrafts((prev) => prev.map((x, j) => (j === i ? e.target.value : x)))}
                  className="flex-1 bg-slate-950 border border-slate-800 rounded px-2 py-1 text-slate-200 text-xs focus:outline-none focus:border-indigo-500 resize-y"
                />
                <button
                  title="Delete step"
                  onClick={() => setDrafts((prev) => prev.filter((_, j) => j !== i))}
                  className="p-1 mt-1 text-slate-500 hover:text-red-400"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
            <button onClick={() => setDrafts((prev) => [...prev, ''])} className="flex items-center gap-1 text-[11px] text-slate-400 hover:text-slate-200">
              <Plus className="w-3 h-3" /> Add a step
            </button>
          </div>
          <textarea
            value={comments}
            onChange={(e) => setComments(e.target.value)}
            placeholder="Comments for a revised plan (optional), e.g. 'also check how the driver talks to the controller'"
            rows={2}
            className="w-full bg-slate-950 border border-slate-800 rounded px-2 py-1 text-slate-200 text-xs focus:outline-none focus:border-indigo-500 resize-y"
          />
          {error && <div className="text-red-400">{error}</div>}
          <div className="flex gap-2 pt-1">
            <button
              disabled={busy || drafts.every((d) => !d.trim())}
              onClick={() => send('approved')}
              className="flex-1 bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white font-medium py-1.5 rounded flex items-center justify-center gap-1"
            >
              <CheckCircle2 className="w-3.5 h-3.5" /> {edited ? 'Approve my edits & start' : 'Approve & start'}
            </button>
            <button
              disabled={busy || (!comments.trim() && !edited)}
              onClick={() => send('revise')}
              className="flex-1 bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white font-medium py-1.5 rounded"
            >
              Revise plan
            </button>
            <button disabled={busy} onClick={() => send('cancelled')} className="px-2 bg-slate-800 hover:bg-red-700 text-slate-200 rounded" title="Cancel the task">
              <XCircle className="w-3.5 h-3.5" />
            </button>
          </div>
        </>
      ) : (
        <ol className="space-y-1">
          {plan.steps.map((s) => (
            <li key={s.step_number} className="flex items-start gap-1.5">
              <StatusIcon status={s.status} />
              <div className="min-w-0">
                <span className={s.status === 'completed' || s.status === 'skipped' ? 'text-slate-400' : 'text-slate-200'}>
                  <span className="text-slate-500">{s.step_number}.</span> {s.title}
                </span>
                {s.note && <div className="text-[11px] text-slate-500 break-words">{s.note}</div>}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
};

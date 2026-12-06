import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { autosaveHint, useAutosave } from '../hooks/useAutosave';
import type { ProviderAccountInfo, Session } from '../types';

const MAX_STEPS = 10000;
const numberText = (v: number) => String(Math.round(v * 100) / 100);

const Hint: React.FC<{ status: Parameters<typeof autosaveHint>[0]; error: string | null }> = ({ status, error }) => {
  const hint = autosaveHint(status, error);
  return hint ? <span className={`text-[10px] ${hint.className}`} title={error || undefined}>{hint.text}</span> : null;
};

/**
 * Step limit of the current chat: on/off switch plus the number of steps. The number saves itself 660 ms after the last
 * keystroke and also applies to a task that is already running. Empty = the default (Settings, else 60 auto-extended to 120).
 */
export const StepLimitField: React.FC<{ session: Session; onUpdated: (s: Session) => void }> = ({ session, onUpdated }) => {
  const [defaultLimit, setDefaultLimit] = useState<number | null>(null);
  useEffect(() => {
    api.getStepLimitSetting().then((s) => setDefaultLimit(s.default_step_limit)).catch(() => {});
  }, []);

  const patch = async (data: Record<string, unknown>) => {
    const updated = await api.updateSession(session.id, data);
    if (!updated || !updated.id) throw new Error(updated?.detail || 'Could not save the step limit');
    onUpdated(updated);
  };

  const field = useAutosave(
    session.step_limit ? String(session.step_limit) : '',
    async (text) => patch({ step_limit: text.trim() === '' ? 0 : parseInt(text, 10) }),
    (text) => text.trim() === '' || (/^\d+$/.test(text.trim()) && parseInt(text, 10) >= 1 && parseInt(text, 10) <= MAX_STEPS),
  );

  const unlimited = !!session.unlimited_steps;
  const shown = defaultLimit ?? 60;
  return (
    <div>
      <div className="flex items-center justify-between mb-0.5">
        <label className="text-[10px] uppercase font-semibold text-slate-500">Step limit</label>
        <Hint status={field.status} error={field.error} />
      </div>
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          role="switch"
          aria-checked={!unlimited}
          onClick={() => patch({ unlimited_steps: !unlimited }).catch(() => {})}
          title={unlimited ? 'No step limit: the agent works until the task is done. Click to limit the steps.' : 'Limited. Click to remove the limit.'}
          className="shrink-0 bg-slate-900 border border-slate-800 rounded px-1.5 py-1 hover:border-slate-600"
        >
          <span className={`inline-block w-7 h-4 rounded-full relative transition-colors align-middle ${unlimited ? 'bg-slate-700' : 'bg-emerald-600'}`}>
            <span className={`absolute top-0.5 w-3 h-3 rounded-full bg-white transition-all ${unlimited ? 'left-0.5' : 'left-3.5'}`} />
          </span>
        </button>
        {unlimited ? (
          <span className="text-xs text-amber-300">Off (unlimited)</span>
        ) : (
          <>
            <input
              value={field.text}
              onChange={(e) => field.setText(e.target.value)}
              onBlur={() => void field.flush()}
              onKeyDown={(e) => { if (e.key === 'Enter') void field.flush(); }}
              inputMode="numeric"
              placeholder={String(shown)}
              title={`Number of steps the agent may take (1-${MAX_STEPS}). Saved automatically. Empty = default (${shown}${defaultLimit ? '' : ', extended up to 120 while it makes progress'}).`}
              className={`w-16 min-w-0 bg-slate-900 border rounded px-2 py-1 text-xs font-mono text-slate-100 focus:outline-none focus:border-indigo-500 ${field.status === 'invalid' ? 'border-red-500/60' : 'border-slate-800'}`}
            />
            <span className="text-[10px] text-slate-500">{field.text.trim() === '' && !defaultLimit ? 'steps (60 → 120)' : 'steps'}</span>
          </>
        )}
      </div>
    </div>
  );
};

/**
 * The one rate-limit delay of the active API key, editable right in the chat header: a number of seconds plus a "learn" switch.
 * The number is saved 660 ms after the last keystroke and used from the next call on (with learn ON the probe restarts from it).
 * Learn ON lowers the delay by 0.1 s per 10 calls without a rate limit; the first rate limit adds 0.5 s, switches learn OFF by
 * itself (the learned state) and the next key takes over. The switch turns learn back on, probing from the number shown.
 */
export const RateDelayField: React.FC<{ account: ProviderAccountInfo; onSaved: () => void }> = ({ account, onSaved }) => {
  const learn = account.rate_limit_learn ?? !account.rate_limit_delay_manual;
  const shownValue = account.rate_limit_delay_seconds ?? 2;

  const parse = (text: string): number | null => {
    const n = Number(text.replace(',', '.').trim());
    return text.trim() !== '' && Number.isFinite(n) && n >= 0 && n <= 60 ? n : null;
  };

  const field = useAutosave(
    numberText(shownValue),
    async (text) => {
      await api.updateFallbackAccount(account.id, { rate_limit_delay_seconds: parse(text)! });
      onSaved();
    },
    (text) => parse(text) !== null,
  );

  const toggle = async () => {
    try {
      // sending the text of the box too means "start from what is shown" when switching
      const n = parse(field.text);
      await api.updateFallbackAccount(account.id, { rate_limit_delay_manual: learn, ...(n !== null && n !== shownValue ? { rate_limit_delay_seconds: n } : {}) });
      onSaved();
    } catch { /* the field keeps showing the saved state */ }
  };

  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-[10px] text-slate-500" title="Minimum seconds between calls on this API key">Rate-limit delay</span>
      <div className="flex items-center gap-1.5">
        <Hint status={field.status} error={field.error} />
        <label
          className="flex items-center gap-1 text-[9px] text-slate-500 cursor-pointer select-none"
          title="Learn mode: lowers the delay by 0.1 s every 10 calls without a rate limit. On a rate limit it adds 0.5 s, switches itself off and the next key is used."
        >
          <input type="checkbox" checked={learn} onChange={() => void toggle()} className="accent-indigo-500 w-3 h-3" />
          learn
        </label>
        <input
          value={field.text}
          onChange={(e) => field.setText(e.target.value)}
          onBlur={() => void field.flush()}
          onKeyDown={(e) => { if (e.key === 'Enter') void field.flush(); }}
          inputMode="decimal"
          title="Seconds (0-60). Saved automatically and used from the next call on."
          className={`w-14 bg-slate-900 border rounded px-1.5 py-0.5 text-right text-[11px] font-mono text-slate-200 focus:outline-none focus:border-indigo-500 ${field.status === 'invalid' ? 'border-red-500/60' : 'border-slate-800'}`}
        />
        <span className="text-[10px] text-slate-500">s</span>
      </div>
    </div>
  );
};

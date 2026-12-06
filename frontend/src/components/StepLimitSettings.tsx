import React, { useEffect, useState } from 'react';
import { api } from '../services/api';
import { autosaveHint, useAutosave } from '../hooks/useAutosave';

const MAX = 10000;

/** Default step limit for every chat (a chat can override it in its header). Saved 660 ms after the last keystroke. */
export const StepLimitSettings: React.FC = () => {
  const [saved, setSaved] = useState<number | null>(null);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    api.getStepLimitSetting().then((s) => { setSaved(s.default_step_limit); setLoaded(true); }).catch(() => setLoaded(true));
  }, []);

  const field = useAutosave(
    saved ? String(saved) : '',
    async (text) => {
      const res = await api.putStepLimitSetting(text.trim() === '' ? null : parseInt(text, 10));
      setSaved(res.default_step_limit ?? null);
    },
    (text) => text.trim() === '' || (/^\d+$/.test(text.trim()) && parseInt(text, 10) >= 1 && parseInt(text, 10) <= MAX),
  );
  const hint = autosaveHint(field.status, field.error);

  return (
    <div className="rounded-2xl border border-slate-800 bg-slate-950 p-4 mb-6">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-slate-100">Default step limit</h3>
        {hint && <span className={`text-xs ${hint.className}`}>{hint.text}</span>}
      </div>
      <p className="text-xs text-slate-500 mt-1 mb-3">
        How many steps the agent may take for one request. A chat can set its own number in the chat header, or switch the limit off.
        Leave empty for the built-in budget: 60 steps, extended up to 120 while the agent keeps making progress. A number you enter is exact.
      </p>
      <div className="flex items-center gap-2">
        <input
          value={field.text}
          disabled={!loaded}
          onChange={(e) => field.setText(e.target.value)}
          onBlur={() => void field.flush()}
          inputMode="numeric"
          placeholder="60"
          className={`w-28 bg-slate-900 border rounded-xl px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-indigo-500 ${field.status === 'invalid' ? 'border-red-500/60' : 'border-slate-800'}`}
        />
        <span className="text-xs text-slate-500">steps (1 – {MAX})</span>
      </div>
    </div>
  );
};

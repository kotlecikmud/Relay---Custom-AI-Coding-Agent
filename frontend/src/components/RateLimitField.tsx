import React from 'react';

export type RateMode = 'learn' | 'manual';

export interface RateLimitValue {
  mode: RateMode;      // learn = the app probes for the lowest working delay, starting from the number; manual = the number stays fixed
  seconds: string;     // text of the one delay input
}

/** Parse the seconds input; null when it is empty or not a number between 0 and 60. */
export const parseDelay = (text: string): number | null => {
  const n = Number(text.replace(',', '.').trim());
  return text.trim() !== '' && Number.isFinite(n) && n >= 0 && n <= 60 ? n : null;
};

/**
 * The ONE delay setting of an API key: a number of seconds between calls and the "learn" switch.
 * Learn ON: every 10 calls without a rate limit lower the delay by 0.1 s; when a rate limit hits, 0.5 s is added, learn switches
 * itself OFF (the learned state) and the next key is used. Learn OFF: the delay stays as typed.
 * Typing a number always works (with learn ON the probe restarts from it); switching learn ON probes from the saved number.
 */
export const RateLimitField: React.FC<{
  value: RateLimitValue;
  onChange: (v: RateLimitValue) => void;
  info?: { current?: number };
}> = ({ value, onChange, info }) => {
  const invalid = parseDelay(value.seconds) === null;
  const learn = value.mode === 'learn';
  return (
    <div>
      <label className="block text-slate-300 font-medium mb-1">
        Rate-limit delay <span className="text-slate-500 font-normal">(minimum seconds between calls on this key)</span>
      </label>
      <div className="flex items-center gap-3 flex-wrap">
        <div className="flex items-center gap-2">
          <input
            type="text"
            inputMode="decimal"
            value={value.seconds}
            onChange={(e) => onChange({ ...value, seconds: e.target.value })}
            placeholder="2"
            className={`w-24 bg-slate-900 border rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500 ${invalid ? 'border-red-500/60' : 'border-slate-800'}`}
          />
          <span className="text-slate-500">seconds (0 – 60)</span>
        </div>
        <label className="flex items-center gap-2 text-slate-300 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={learn}
            onChange={(e) => onChange({ ...value, mode: e.target.checked ? 'learn' : 'manual' })}
            className="accent-indigo-500"
          />
          Learn
        </label>
      </div>
      <p className="text-[11px] text-slate-500 leading-relaxed mt-1.5">
        {learn ? (
          <>
            Learn mode: the number is the starting point. Every 10 calls without a rate limit lower the delay by 0.1 s. When a rate limit
            hits, 0.5 s is added, learn mode switches itself off (the delay is then kept as learned) and the next key is used.
            {info && info.current !== undefined && (
              <span className="text-slate-400"> Now waiting {info.current.toFixed(1)} s.</span>
            )}
          </>
        ) : (
          'The delay stays exactly as entered. Turn learn on to let the app lower it step by step until a rate limit shows where the limit is.'
        )}
      </p>
      {invalid && <p className="text-[11px] text-red-400 mt-1">Enter a number between 0 and 60.</p>}
    </div>
  );
};

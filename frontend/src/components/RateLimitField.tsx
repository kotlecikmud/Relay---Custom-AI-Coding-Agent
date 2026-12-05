import React from 'react';

export type RateMode = 'learn' | 'manual';

export interface RateLimitValue {
  mode: RateMode;      // learn = the app keeps learning the delay, starting from the number; manual = the number stays fixed
  seconds: string;     // text of the one delay input
}

/** Parse the seconds input; null when it is empty or not a number between 0 and 60. */
export const parseDelay = (text: string): number | null => {
  const n = Number(text.replace(',', '.').trim());
  return text.trim() !== '' && Number.isFinite(n) && n >= 0 && n <= 60 ? n : null;
};

/**
 * The ONE delay setting of an API key: a number of seconds between calls and a switch that says whether the app keeps
 * learning it. Typing a new number replaces what is in use now (and, in learn mode, throws away the learned samples,
 * so learning restarts from that number). Switching to learn mode starts learning from the number that is saved.
 * `info` (edit dialog only) shows what the app has learned so far.
 */
export const RateLimitField: React.FC<{
  value: RateLimitValue;
  onChange: (v: RateLimitValue) => void;
  info?: { current?: number; samples?: number };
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
          Learn mode
        </label>
      </div>
      <p className="text-[11px] text-slate-500 leading-relaxed mt-1.5">
        {learn ? (
          <>
            The number is the starting point. Every 10 calls without a rate limit the delay is lowered by 0.1 s; a rate limit adds 0.5 s and switches to manual mode.
            Changing the number replaces the delay in use and clears what was learned.
            {info && info.current !== undefined && (
              <span className="text-slate-400">
                {' '}Now waiting {info.current.toFixed(1)} s{info.samples !== undefined ? `, learned from ${info.samples} calls` : ''}.
              </span>
            )}
          </>
        ) : (
          'The delay stays exactly as entered. Turn learn mode on to let the app adjust it, starting from this number.'
        )}
      </p>
      {invalid && <p className="text-[11px] text-red-400 mt-1">Enter a number between 0 and 60.</p>}
    </div>
  );
};

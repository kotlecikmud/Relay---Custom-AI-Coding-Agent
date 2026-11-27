import React from 'react';

export type RateMode = 'auto' | 'manual';

export interface RateLimitValue {
  mode: RateMode;
  seconds: string; // text of the input; only used (and validated) in manual mode
}

/** Parse the seconds input; null when it is empty or not a number >= 0. */
export const parseDelay = (text: string): number | null => {
  const n = Number(text.replace(',', '.').trim());
  return text.trim() !== '' && Number.isFinite(n) && n >= 0 && n <= 60 ? n : null;
};

/**
 * "Delay between calls" for one API key: learn it automatically, or fix it by hand.
 * `info` (edit dialog only) shows what the app has learned so far for this key.
 */
export const RateLimitField: React.FC<{
  value: RateLimitValue;
  onChange: (v: RateLimitValue) => void;
  info?: { limit?: number; current?: number; samples?: number; wasManual?: boolean };
}> = ({ value, onChange, info }) => {
  const invalid = value.mode === 'manual' && parseDelay(value.seconds) === null;
  return (
    <div>
      <label className="block text-slate-300 font-medium mb-1">
        Rate limit <span className="text-slate-500 font-normal">(minimum seconds between calls on this key)</span>
      </label>
      <div className="flex rounded-xl border border-slate-800 overflow-hidden mb-2 w-fit">
        {(['auto', 'manual'] as RateMode[]).map((m) => (
          <button
            key={m}
            type="button"
            onClick={() => onChange({ ...value, mode: m, seconds: m === 'manual' && !value.seconds && info?.limit !== undefined ? String(info.limit) : value.seconds })}
            className={`px-3 py-1.5 text-[11px] font-medium ${value.mode === m ? 'bg-indigo-600 text-white' : 'bg-slate-900 text-slate-400 hover:text-white'}`}
          >
            {m === 'auto' ? 'Automatic (learned)' : 'Manual'}
          </button>
        ))}
      </div>
      {value.mode === 'manual' ? (
        <div className="flex items-center gap-2">
          <input
            type="text"
            inputMode="decimal"
            value={value.seconds}
            onChange={(e) => onChange({ ...value, seconds: e.target.value })}
            placeholder="e.g. 2.5"
            className={`w-28 bg-slate-900 border rounded-xl px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500 ${invalid ? 'border-red-500/60' : 'border-slate-800'}`}
          />
          <span className="text-slate-500">seconds (0 – 60). Learning is off for this key.</span>
        </div>
      ) : (
        <p className="text-[11px] text-slate-500 leading-relaxed">
          Every 10 calls without a rate limit the delay is lowered by 0.1 s; a rate limit raises it by 0.2 s. The key's limit is the median of the last
          200 delays that did not trigger a limit. It is kept between restarts and days.
          {info && info.limit !== undefined && !info.wasManual && (
            <span className="text-slate-400">
              {' '}Now: limit {info.limit.toFixed(1)} s{info.current !== undefined ? `, waiting ${info.current.toFixed(1)} s` : ''}
              {info.samples !== undefined ? `, based on ${info.samples} calls` : ''}.
            </span>
          )}
        </p>
      )}
      {invalid && <p className="text-[11px] text-red-400 mt-1">Enter a number between 0 and 60.</p>}
    </div>
  );
};

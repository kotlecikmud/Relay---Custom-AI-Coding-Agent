import { useCallback, useEffect, useRef, useState } from 'react';

export type AutosaveStatus = 'idle' | 'pending' | 'saving' | 'saved' | 'invalid' | 'error';

/** Wait this long after the last keystroke before saving. */
export const AUTOSAVE_DELAY_MS = 660;

/**
 * A text field that saves itself: 660 ms after the last change (or at once on blur / Enter / when the field goes away).
 *
 *  - `external` is the saved value; while the user is not editing, the field follows it.
 *  - Invalid text is never saved (status 'invalid'); the saved value stays as it was.
 *  - A failed save keeps the text and reports the error; the next change or blur tries again.
 *  - Typing during a save is never lost: the field only counts as saved if the text did not change meanwhile.
 */
export function useAutosave(
  external: string,
  onSave: (text: string) => Promise<void>,
  isValid: (text: string) => boolean,
  delayMs: number = AUTOSAVE_DELAY_MS,
) {
  const [text, setTextState] = useState(external);
  const [status, setStatus] = useState<AutosaveStatus>('idle');
  const [error, setError] = useState<string | null>(null);

  const dirty = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const fade = useRef<number | undefined>(undefined);
  const latest = useRef({ text, onSave, isValid });
  latest.current = { text, onSave, isValid };

  // Follow the saved value whenever the user is not in the middle of editing
  useEffect(() => {
    if (!dirty.current) setTextState(external);
  }, [external]);

  const flush = useCallback(async () => {
    window.clearTimeout(timer.current);
    if (!dirty.current) return;
    const { text: current, onSave: save, isValid: valid } = latest.current;
    if (!valid(current)) {
      setStatus('invalid');
      return;
    }
    setStatus('saving');
    try {
      await save(current);
      setError(null);
      if (latest.current.text === current) {
        dirty.current = false;
        setStatus('saved');
        window.clearTimeout(fade.current);
        fade.current = window.setTimeout(() => setStatus((s) => (s === 'saved' ? 'idle' : s)), 1500);
      } else {
        setStatus('pending'); // typed during the save: that newer text has its own timer
      }
    } catch (err) {
      setStatus('error');
      setError(err instanceof Error ? err.message : 'Could not save');
    }
  }, []);

  const setText = useCallback(
    (next: string) => {
      dirty.current = true;
      latest.current = { ...latest.current, text: next };
      setTextState(next);
      setStatus('pending');
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => void flush(), delayMs);
    },
    [delayMs, flush],
  );

  // Leaving the field with an unsaved change saves it instead of dropping it
  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
      window.clearTimeout(fade.current);
      if (dirty.current) void flush();
    },
    [flush],
  );

  return { text, setText, status, error, flush };
}

/** Small "saving… / saved / invalid" hint next to an autosaving field. */
export const autosaveHint = (status: AutosaveStatus, error: string | null): { text: string; className: string } | null => {
  switch (status) {
    case 'pending': return { text: 'editing…', className: 'text-slate-500' };
    case 'saving': return { text: 'saving…', className: 'text-slate-400' };
    case 'saved': return { text: 'saved ✓', className: 'text-emerald-400' };
    case 'invalid': return { text: 'not saved: invalid', className: 'text-red-400' };
    case 'error': return { text: error || 'save failed', className: 'text-red-400' };
    default: return null;
  }
};

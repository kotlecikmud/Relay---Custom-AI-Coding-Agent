import { en } from './en';
import type { TranslationKey } from './en';
import type { UpdateApiError } from '../services/api';

type T = (key: TranslationKey, vars?: Record<string, string | number>) => string;

/** Localised text for an error coming from the update API (stable `code`, English `message` as a fallback). */
export function updateErrorText(t: T, err: { code?: string; message?: string; info?: Record<string, unknown> } | UpdateApiError): string {
  const code = (err as { code?: string }).code || 'generic';
  const key = `upd.err.${code}` as TranslationKey;
  const info = ((err as UpdateApiError).info || {}) as Record<string, unknown>;
  if (key in en) {
    const files = Array.isArray(info.files) ? (info.files as string[]).slice(0, 5).join(', ') : '';
    return t(key, { files, message: String(err.message || '') });
  }
  return t('upd.err.generic', { message: String(err.message || code) });
}

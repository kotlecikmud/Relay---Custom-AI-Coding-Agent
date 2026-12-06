import { create } from 'zustand';
import { en, type TranslationKey } from './en';
import { pl } from './pl';

export type Locale = 'en' | 'pl';
export const LOCALES: { id: Locale; label: string; short: string }[] = [
  { id: 'en', label: 'English', short: 'EN' },
  { id: 'pl', label: 'Polski', short: 'PL' },
];

const STORAGE_KEY = 'relay.locale';
const dictionaries: Record<Locale, Record<TranslationKey, string>> = { en, pl };

function initialLocale(): Locale {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === 'en' || saved === 'pl') return saved;
  } catch {
    /* storage unavailable */
  }
  return typeof navigator !== 'undefined' && navigator.language?.toLowerCase().startsWith('pl') ? 'pl' : 'en';
}

interface LocaleState {
  locale: Locale;
  setLocale: (locale: Locale) => void;
}

export const useLocaleStore = create<LocaleState>((set) => ({
  locale: initialLocale(),
  setLocale: (locale) => {
    try {
      localStorage.setItem(STORAGE_KEY, locale);
    } catch {
      /* ignore */
    }
    document.documentElement.lang = locale;
    set({ locale });
  },
}));

type Vars = Record<string, string | number>;

export function translate(locale: Locale, key: TranslationKey, vars?: Vars): string {
  let text = dictionaries[locale][key] ?? en[key] ?? key;
  if (vars) for (const [k, v] of Object.entries(vars)) text = text.split(`{${k}}`).join(String(v));
  return text;
}

/** Pick the user's language from a `{ en, pl }` object (changelog text); falls back to English. */
export function pick(obj: Partial<Record<Locale, string>> | undefined, locale: Locale): string {
  return (obj && (obj[locale] || obj.en)) || '';
}

export function useI18n() {
  const locale = useLocaleStore((s) => s.locale);
  const setLocale = useLocaleStore((s) => s.setLocale);
  return {
    locale,
    setLocale,
    t: (key: TranslationKey, vars?: Vars) => translate(locale, key, vars),
    pick: (obj: Partial<Record<Locale, string>> | undefined) => pick(obj, locale),
    formatDate: (iso?: string | null) => {
      if (!iso) return '';
      const d = new Date(iso);
      return isNaN(d.getTime()) ? iso : d.toLocaleString(locale === 'pl' ? 'pl-PL' : 'en-GB');
    },
  };
}

export type { TranslationKey };

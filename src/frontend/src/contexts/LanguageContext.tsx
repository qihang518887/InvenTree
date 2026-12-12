import { i18n } from '@lingui/core';
import { I18nProvider } from '@lingui/react';
import { LoadingOverlay, Text } from '@mantine/core';
import { type JSX, useEffect, useState } from 'react';

import { useStoredTableState } from '@lib/states/StoredTableState';
import { api } from '../App';
import { markLocaleReady } from '../functions/localeReady';
import { useLocalState } from '../states/LocalState';
import { useServerApiState } from '../states/ServerApiState';
import { fetchGlobalStates } from '../states/states';

export const defaultLocale = 'en';

/*
 * Function which returns a record of supported languages.
 * Note that this is not a constant, as it is used in the LanguageSelect component
 */
export const getSupportedLanguages = (): Record<string, string> => {
  return {
    ar: 'العربية',
    bg: 'Български',
    ca: 'Català',
    cs: 'Čeština',
    da: 'Dansk',
    de: 'Deutsch',
    el: 'Ελληνικά',
    en: 'English',
    es: 'Español',
    es_MX: 'Español (México)',
    et: 'Eesti',
    fa: 'فارسی',
    fi: 'Suomi',
    fr: 'Français',
    he: 'עברית',
    hi: 'हिन्दी',
    hu: 'Magyar',
    it: 'Italiano',
    ja: '日本語',
    ko: '한국어',
    lt: 'Lietuvių',
    lv: 'Latviešu',
    nl: 'Nederlands',
    no: 'Norsk',
    pl: 'Polski',
    pt: 'Português',
    pt_BR: 'Português (Brasil)',
    ro: 'Română',
    ru: 'Русский',
    sk: 'Slovenčina',
    sl: 'Slovenščina',
    sr: 'Српски',
    sv: 'Svenska',
    th: 'ไทย',
    tr: 'Türkçe',
    uk: 'Українська',
    vi: 'Tiếng Việt',
    zh_Hans: '中文（简体）',
    zh_Hant: '中文（繁體）'
  };
};

export function LanguageContext({
  children
}: Readonly<{ children: JSX.Element }>) {
  const language = useLocalState((state) => state.language);
  const serverDefault = useServerApiState((state) => state.server.default_locale);
  const locale = language || serverDefault || defaultLocale;
  const [loadedState, setLoadedState] = useState<'loading' | 'loaded' | 'error'>('loading');

  useEffect(() => {
    let active = true;
    activateLocale(locale, () => active).then(() => {
      if (!active) return;
      const locales = [locale, serverDefault, 'en-us']
        .filter((code): code is string => !!code && code !== 'pseudo-LOCALE')
        .map((code) => code.replaceAll('_', '-').toLowerCase());
      const header = [...new Set(locales)].join(', ');
      if (api.defaults.headers.common['Accept-Language'] !== header) {
        api.defaults.headers.common['Accept-Language'] = header;
        fetchGlobalStates(true);
        useStoredTableState.getState().clearTableColumnNames();
      }
      setLoadedState('loaded');
    }).catch((error) => {
      console.error('Failed to load translations', error);
      if (active) setLoadedState('error');
    });
    return () => { active = false; };
  }, [locale, serverDefault]);

  if (loadedState === 'loading') {
    return <LoadingOverlay visible={true} />;
  }

  /* istanbul ignore next */
  if (loadedState === 'error') {
    return (
      <Text>
        An error occurred while loading translations, see browser console for
        details.
      </Text>
    );
  }

  // only render the i18n Provider if the locales are fully activated, otherwise we end
  // up with an error in the browser console
  return <I18nProvider i18n={i18n}>{children}</I18nProvider>;
}

export function getPriorityLocale(): string {
  const serverDefault = useServerApiState.getState().server.default_locale;
  const userDefault = useLocalState.getState().language;

  return userDefault || serverDefault || defaultLocale;
}

export async function activateLocale(
  locale: string | null,
  isCurrent = () => true
) {
  const requested = (locale || getPriorityLocale()).replaceAll('-', '_').toLowerCase();
  const supported = Object.keys(getSupportedLanguages());
  const localeDir = supported.find((key) => key.toLowerCase() === requested)
    ?? supported.find((key) => key === requested.split('_')[0])
    ?? defaultLocale;
  const { messages } = await import(`../locales/${localeDir}/messages.ts`);
  if (!isCurrent()) return;
  i18n.load(localeDir, messages);
  i18n.activate(localeDir);
  markLocaleReady();
}

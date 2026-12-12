import { Select } from '@mantine/core';

import { t } from '@lingui/core/macro';
import { useShallow } from 'zustand/react/shallow';
import { getSupportedLanguages } from '../../contexts/LanguageContext';
import { useLocalState } from '../../states/LocalState';

export function LanguageSelect({ width = 80 }: Readonly<{ width?: number }>) {
  const [locale, setLanguage] = useLocalState(
    useShallow((state) => [state.language, state.setLanguage])
  );
  const langOptions = Object.entries(getSupportedLanguages()).map(
    ([value, label]) => ({ value, label })
  );

  return (
    <Select
      w={width}
      data={[
        {
          value: '',
          label: t`Default Language`
        },
        ...langOptions
      ]}
      value={locale || ''}
      onChange={(value) => setLanguage(value)}
      searchable
      aria-label={t`Select language`}
    />
  );
}

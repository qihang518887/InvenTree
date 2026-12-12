import { ApiEndpoints } from '@lib/enums/ApiEndpoints';
import { apiUrl } from '@lib/functions/Api';
import { t } from '@lingui/core/macro';
import { Alert, Button, PasswordInput, Select, Stack, TextInput, Title } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { api } from '../../../../App';
import { showApiErrorMessage } from '../../../../functions/notifications';
import { useUserState } from '../../../../states/UserState';

type Member = { id: number; username: string; first_name: string; last_name: string; role: string };
const empty = {username: '', first_name: '', last_name: '', role: 'reader'};

export function StockroomMembers() {
  const url = `${apiUrl(ApiEndpoints.user_list)}stockroom-members/`;
  const owner = useUserState((state) => state.user?.pk);
  const members = useQuery({queryKey: ['stockroom-members', owner], queryFn: async () => (await api.get<Member[]>(url)).data, retry: false});
  const [id, setId] = useState('new');
  const [form, setForm] = useState(empty);
  const [password, setPassword] = useState('');
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!members.data) return null;
  return <form onSubmit={async (e) => {
    e.preventDefault();
    setBusy(true);
    setSaved(false);
    try {
      const data = {...form, ...(password ? {password} : {})};
      if (id === 'new') await api.post(url, data);
      else await api.patch(`${url}${id}/`, data);
      setPassword('');
      setId('new');
      setForm(empty);
      await members.refetch();
      setSaved(true);
    } catch (error) { showApiErrorMessage({error, title: t`Error updating user`}); }
    finally { setBusy(false); }
  }}>
    <Stack>
      <Title order={4}>{t`Stockroom members`}</Title>
      <Select label={t`User`} value={id} allowDeselect={false} data={[{value: 'new', label: t`Add User`}, ...members.data.map(m => ({value: String(m.id), label: m.username}))]} onChange={value => {
        const m = members.data.find(row => String(row.id) === value);
        setId(value || 'new'); setForm(m ? {username: m.username, first_name: m.first_name, last_name: m.last_name, role: m.role} : empty); setPassword(''); setSaved(false);
      }} />
      <TextInput required label={t`Username`} value={form.username} onChange={e => setForm({...form, username:e.currentTarget.value})}/>
      <TextInput label={t`First Name`} value={form.first_name} onChange={e => setForm({...form, first_name:e.currentTarget.value})}/>
      <TextInput label={t`Last Name`} value={form.last_name} onChange={e => setForm({...form, last_name:e.currentTarget.value})}/>
      <Select required allowDeselect={false} label={t`Role`} value={form.role} data={[{value:'reader',label:t`Stockroom reader`},{value:'borrower',label:t`Stockroom borrower`},{value:'maintainer',label:t`Stockroom maintainer`}]} onChange={role => role && setForm({...form,role})}/>
      <PasswordInput required={id === 'new'} label={t`New Password`} autoComplete='new-password' value={password} onChange={e => setPassword(e.currentTarget.value)}/>
      <Button type='submit' loading={busy}>{t`Save`}</Button>
      {saved && <Alert color='green'>{t`User updated successfully`}</Alert>}
    </Stack>
  </form>;
}

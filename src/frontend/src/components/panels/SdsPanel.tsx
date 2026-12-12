import { t } from '@lingui/core/macro';
import { Anchor, Button, FileButton, Group, Stack, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconFileDescription } from '@tabler/icons-react';
import { useState } from 'react';
import { ApiEndpoints } from '@lib/enums/ApiEndpoints';
import { ModelType } from '@lib/enums/ModelType';
import { apiUrl } from '@lib/functions/Api';
import useTable from '@lib/hooks/UseTable';
import type { PanelType } from '@lib/types/Panel';
import { useApi } from '../../contexts/ApiContext';
import { generateUrl } from '../../functions/urls';
import { useUserState } from '../../states/UserState';
import { InvenTreeTable } from '../tables/InvenTreeTable';

// Both routes use the specification as the owner. Never copy a sheet onto a bottle.
export function sdsPanel(partId: number, visible: boolean): PanelType {
  return {
    name: 'sds',
    label: t`SDS`,
    icon: <IconFileDescription />,
    hidden: !visible || !partId,
    content: <SpecificationSds key={partId} partId={partId} />
  };
}

function SpecificationSds({ partId }: Readonly<{ partId: number }>) {
  const table = useTable('specification-sds');
  const api = useApi();
  const user = useUserState();
  const [uploading, setUploading] = useState(false);
  const url = apiUrl(ApiEndpoints.attachment_list);

  async function upload(file: File | null) {
    if (!file) return;
    const data = new FormData();
    data.append('model_type', ModelType.part);
    data.append('model_id', String(partId));
    data.append('attachment', file);
    data.append('tags', JSON.stringify(['SDS']));
    setUploading(true);
    try {
      await api.post(url, data, { params: { tags: true } });
      table.refreshTable();
      notifications.show({ message: t`SDS uploaded`, color: 'green' });
    } catch {
      notifications.show({ message: t`SDS upload failed`, color: 'red' });
    } finally {
      setUploading(false);
    }
  }

  return (
    <Stack>
      <Text fw={600}>{t`SDS (Safety Data Sheet)`}</Text>
      <Text size='sm'>{t`Shared by all bottles of this specification.`}</Text>
      <InvenTreeTable url={url} tableState={table} columns={[
        { accessor: 'filename', title: t`SDS`, render: (row) => {
          const href = row.attachment ? generateUrl(row.attachment) : row.link;
          return <Group>
            <Text>{row.filename || row.link}</Text>
            <Anchor href={href} target='_blank' rel='noopener noreferrer'>{t`View SDS`}</Anchor>
            {row.attachment && <Anchor href={href} download={row.filename}>{t`Download SDS`}</Anchor>}
          </Group>;
        } }
      ]} props={{
        noRecordsText: t`No SDS available`,
        params: { model_type: ModelType.part, model_id: partId, tag_name: 'SDS' },
        tableActions: user.hasChangePermission(ModelType.part) ? [
          <FileButton key='upload-sds' onChange={upload}>
            {(props) => <Button {...props} loading={uploading}>{t`Upload SDS`}</Button>}
          </FileButton>
        ] : []
      }} />
    </Stack>
  );
}

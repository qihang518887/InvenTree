import { ApiEndpoints } from '@lib/enums/ApiEndpoints';
import { ModelType } from '@lib/enums/ModelType';
import { apiUrl } from '@lib/functions/Api';
import { formatDecimal } from '@lib/functions/Formatting';
import { getDetailUrl } from '@lib/functions/Navigation';
import useTable from '@lib/hooks/UseTable';
import type { TableColumn } from '@lib/types/Tables';
import { t } from '@lingui/core/macro';
import {
  Alert,
  Anchor,
  Button,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
  Title
} from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { InvenTreeTable } from '../../components/tables/InvenTreeTable';
import { useApi } from '../../contexts/ApiContext';

type BottleGroup = {
  part: number;
  name: string;
  revision: string | null;
  ipn: string | null;
  units: string;
  opened: boolean;
  on_loan: boolean;
  bottles: number;
  quantity: string;
};

function partLabel(group: BottleGroup) {
  return [group.name, group.revision, group.ipn].filter(Boolean).join(' · ');
}

function groupKey(group: BottleGroup) {
  return `${group.part}-${group.opened}-${group.on_loan}`;
}

function BottleGroupItems({
  locationId,
  group
}: Readonly<{ locationId: number; group: BottleGroup }>) {
  const table = useTable('bottle-summary-items');
  const columns: TableColumn[] = useMemo(
    () => [
      {
        accessor: 'pk',
        title: t`Bottle Record`,
        render: ({ pk }) => (
          <Anchor component={Link} to={getDetailUrl(ModelType.stockitem, pk)}>
            #{pk}
          </Anchor>
        )
      },
      {
        accessor: 'quantity',
        title: t`Remaining Quantity`,
        render: ({ quantity }) =>
          `${formatDecimal(quantity)} ${group.units}`.trim()
      },
      {
        accessor: group.on_loan ? 'loan_return_location' : 'location',
        title: group.on_loan ? t`Return Location` : t`Current Location`,
        render: (item) => {
          const location = group.on_loan
            ? item.loan_return_location_detail
            : item.location_detail;
          return location ? (
            <Anchor
              component={Link}
              to={getDetailUrl(ModelType.stocklocation, location.pk)}
            >
              {location.pathstring}
            </Anchor>
          ) : '—';
        }
      },
      ...(group.on_loan
        ? [{ accessor: 'borrower_name', title: t`Current Borrower` }]
        : [])
    ],
    [group]
  );

  return (
    <InvenTreeTable
      url={apiUrl(ApiEndpoints.stock_item_list)}
      tableState={table}
      columns={columns}
      props={{
        enableSelection: false,
        enableFilters: false,
        enableSearch: false,
        params: {
          part: group.part,
          include_variants: false,
          bottle_location: locationId,
          bottle_opened: group.opened,
          bottle_on_loan: group.on_loan,
          location_detail: !group.on_loan,
          loan_return_location_detail: group.on_loan,
          borrower_name: group.on_loan
        }
      }}
    />
  );
}

export function BottleStockSummary({
  locationId,
  partId
}: Readonly<{ locationId: number; partId?: number }>) {
  const api = useApi();
  const [search, setSearch] = useState('');
  const [selectedKey, setSelectedKey] = useState<string>();
  const { isPending, isError, data } = useQuery({
    queryKey: ['bottle-summary', locationId],
    queryFn: async () =>
      (await api.get<BottleGroup[]>(
        apiUrl(ApiEndpoints.stock_location_bottle_summary, locationId)
      )).data
  });

  if (isPending) return <Skeleton height={80} />;
  if (isError) {
    return <Alert color='red'>{t`Could not load the bottle summary`}</Alert>;
  }

  const term = search.trim().toLocaleLowerCase();
  const groups = data.filter(
    (group) =>
      (partId === undefined || group.part === partId) &&
      partLabel(group).toLocaleLowerCase().includes(term)
  );

  return (
    <Stack>
      <Text size='sm' c='dimmed'>
        {partId === undefined
          ? t`Scope: this location and its sublocations.`
          : t`Scope: this part at the bottle's current or return location and its sublocations.`}
      </Text>
      {partId === undefined && (
        <TextInput
          label={t`Find a part`}
          placeholder={t`Search by name or part number`}
          value={search}
          onChange={(event) => setSearch(event.currentTarget.value)}
        />
      )}
      {[false, true].map((onLoan) => {
        const rows = groups.filter((group) => group.on_loan === onLoan);
        const selected = rows.find((group) => groupKey(group) === selectedKey);
        return (
          <Stack key={String(onLoan)} gap='xs'>
            <Title order={4}>{onLoan ? t`Checked Out` : t`In Location`}</Title>
            {rows.length === 0 ? (
              <Text c='dimmed'>{t`No matching bottles`}</Text>
            ) : (
              <Table.ScrollContainer minWidth={440}>
                <Table>
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th>{t`Part`}</Table.Th>
                      <Table.Th>{t`Opening Status`}</Table.Th>
                      <Table.Th>{t`Bottle Count`}</Table.Th>
                      <Table.Th>{t`Remaining Quantity`}</Table.Th>
                      <Table.Th>{t`Bottles`}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {rows.map((group) => {
                      const key = groupKey(group);
                      const expanded = key === selectedKey;
                      return (
                        <Table.Tr key={key}>
                          <Table.Td>{partLabel(group)}</Table.Td>
                          <Table.Td>{group.opened ? t`Opened` : t`Unopened`}</Table.Td>
                          <Table.Td>{group.bottles}</Table.Td>
                          <Table.Td>
                            {[group.quantity, group.units].filter(Boolean).join(' ')}
                          </Table.Td>
                          <Table.Td>
                            <Button
                              size='compact-sm'
                              variant='subtle'
                              aria-expanded={expanded}
                              onClick={() => setSelectedKey(expanded ? undefined : key)}
                            >
                              {expanded ? t`Hide Bottles` : t`View Bottles`}
                            </Button>
                          </Table.Td>
                        </Table.Tr>
                      );
                    })}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            )}
            {selected && (
              <BottleGroupItems
                key={groupKey(selected)}
                locationId={locationId}
                group={selected}
              />
            )}
          </Stack>
        );
      })}
    </Stack>
  );
}

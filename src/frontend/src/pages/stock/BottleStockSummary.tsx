import { ApiEndpoints } from '@lib/enums/ApiEndpoints';
import { ModelType } from '@lib/enums/ModelType';
import { apiUrl } from '@lib/functions/Api';
import { getDetailUrl } from '@lib/functions/Navigation';
import useTable from '@lib/hooks/UseTable';
import type { TableColumn } from '@lib/types/Tables';
import { t } from '@lingui/core/macro';
import {
  Alert,
  Anchor,
  Button,
  Select,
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
import { bottleStateLabel } from '../../functions/bottle';

type BottleGroup = {
  part: number;
  name: string;
  revision: string | null;
  ipn: string | null;
  opened: boolean;
  on_loan: boolean;
  bottles: number;
  total_bottles: number;
  exhausted: boolean;
};

type BottleClassPart = {
  part: number;
  name: string;
  revision: string | null;
  ipn: string | null;
  unopened: number;
  opened: number;
};

type BottleClassSummaryData = {
  part: number;
  template: number;
  name: string;
  ipn: string | null;
  unopened: number;
  opened: number;
  total: number;
  parts: BottleClassPart[];
};

function partLabel(part: { name: string; revision: string | null; ipn: string | null }) {
  return [part.name, part.revision, part.ipn].filter(Boolean).join(' · ');
}

function groupKey(group: BottleGroup) {
  return `${group.part}-${group.opened}-${group.exhausted}-${group.on_loan}`;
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
        accessor: 'serial',
        title: t`Serial Number`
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
          bottle_exhausted: group.exhausted,
          bottle_on_loan: group.on_loan,
          location_detail: !group.on_loan,
          loan_return_location_detail: group.on_loan,
          borrower_name: group.on_loan
        }
      }}
    />
  );
}

export function BottleStockSummary({ locationId }: Readonly<{ locationId: number }>) {
  const api = useApi();
  const [search, setSearch] = useState('');
  const [scopeId, setScopeId] = useState<number>(locationId);
  const [selectedKey, setSelectedKey] = useState<string>();
  const layers = useQuery({
    queryKey: ['stock-location-children', locationId],
    queryFn: async () =>
      (
        await api.get<{ count: number; results: { pk: number; name: string }[] }>(
          apiUrl(ApiEndpoints.stock_location_list),
          { params: { parent: locationId, limit: 100 } }
        )
      ).data.results
  });
  const { isPending, isError, data } = useQuery({
    queryKey: ['bottle-summary', scopeId],
    queryFn: async () =>
      (await api.get<BottleGroup[]>(
        apiUrl(ApiEndpoints.stock_location_bottle_summary, scopeId)
      )).data
  });

  if (isPending) return <Skeleton height={80} />;
  if (isError) {
    return <Alert color='red'>{t`Could not load the bottle summary`}</Alert>;
  }

  const term = search.trim().toLocaleLowerCase();
  const groups = data.filter((group) =>
    partLabel(group).toLocaleLowerCase().includes(term)
  );
  const layerOptions =
    layers.data?.map((layer) => ({
      value: String(layer.pk),
      label: layer.name
    })) ?? [];

  return (
    <Stack>
      <Text size='sm' c='dimmed'>
        {t`Scope: this location and its sublocations. The warehouse column counts bottles held anywhere.`}
      </Text>
      {layerOptions.length > 0 && (
        <Select
          label={t`Layer`}
          value={String(scopeId)}
          allowDeselect={false}
          data={[
            { value: String(locationId), label: t`All Sub-locations` },
            ...layerOptions
          ]}
          onChange={(value) => {
            if (value) setScopeId(Number(value));
          }}
        />
      )}
      <TextInput
        label={t`Find a part`}
        placeholder={t`Search by name or part number`}
        value={search}
        onChange={(event) => setSearch(event.currentTarget.value)}
      />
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
                      <Table.Th>{t`Bottle State`}</Table.Th>
                      <Table.Th>{t`In Location`}</Table.Th>
                      <Table.Th>{t`In Warehouse`}</Table.Th>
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
                          <Table.Td>
                            {bottleStateLabel(group.opened, group.exhausted)}
                          </Table.Td>
                          <Table.Td>{group.bottles}</Table.Td>
                          <Table.Td>{group.total_bottles}</Table.Td>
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
                locationId={scopeId}
                group={selected}
              />
            )}
          </Stack>
        );
      })}
    </Stack>
  );
}

export function BottleClassSummary({ partId }: Readonly<{ partId: number }>) {
  const api = useApi();
  const { isPending, isError, data } = useQuery({
    queryKey: ['bottle-class-summary', partId],
    queryFn: async () =>
      (
        await api.get<BottleClassSummaryData>(
          apiUrl(ApiEndpoints.stock_part_bottle_summary, partId)
        )
      ).data
  });

  if (isPending) return <Skeleton height={80} />;
  if (isError) {
    return <Alert color='red'>{t`Could not load the class summary`}</Alert>;
  }

  return (
    <Stack>
      <Text size='sm' c='dimmed'>
        {t`Whole warehouse: packaging specifications of the same template are merged.`}
      </Text>
      <Table.ScrollContainer minWidth={440}>
        <Table>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>{t`Part`}</Table.Th>
              <Table.Th>{t`Unopened`}</Table.Th>
              <Table.Th>{t`Opened`}</Table.Th>
              <Table.Th>{t`Total`}</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            <Table.Tr>
              <Table.Td>
                <Text fw={600}>{data.name}</Text>
                <Text size='xs' c='dimmed'>
                  {t`Same class total`}
                </Text>
              </Table.Td>
              <Table.Td>
                <Text fw={600}>{data.unopened}</Text>
              </Table.Td>
              <Table.Td>
                <Text fw={600}>{data.opened}</Text>
              </Table.Td>
              <Table.Td>
                <Text fw={600}>{data.total}</Text>
              </Table.Td>
            </Table.Tr>
            {data.parts.length > 1 &&
              data.parts.map((part) => (
                <Table.Tr key={part.part}>
                  <Table.Td>
                    <Anchor component={Link} to={getDetailUrl(ModelType.part, part.part)}>
                      {partLabel(part)}
                    </Anchor>
                  </Table.Td>
                  <Table.Td>{part.unopened}</Table.Td>
                  <Table.Td>{part.opened}</Table.Td>
                  <Table.Td>{part.unopened + part.opened}</Table.Td>
                </Table.Tr>
              ))}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
    </Stack>
  );
}

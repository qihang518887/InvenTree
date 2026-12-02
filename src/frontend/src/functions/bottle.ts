import { t } from '@lingui/core/macro';

export function isSerializedBottle(item?: { serial?: string; quantity?: number | string }) {
  return !!item?.serial?.trim() && Number(item.quantity) === 1;
}

export function bottleStateLabel(opened: boolean, exhausted: boolean) {
  return exhausted ? t`Exhausted` : opened ? t`Opened` : t`Unopened`;
}

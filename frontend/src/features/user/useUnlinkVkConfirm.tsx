import { Stack, Text } from '@mantine/core';
import { modals } from '@mantine/modals';

import { useUnlinkVk, type UserResponse } from '@/shared/api';
import { notifyError, notifySuccess } from '@/shared/lib/notify';

export function useUnlinkVkConfirm(): (user: UserResponse) => void {
  const unlink = useUnlinkVk({
    mutation: {
      onSuccess: () => {
        notifySuccess('Привязка ВК сброшена');
      },
      onError: notifyError,
    },
  });

  return (user) => {
    modals.openConfirmModal({
      title: 'Сбросить привязку ВК?',
      children: (
        <Stack gap="xs">
          <Text size="sm">
            {user.full_name}, id{user.vk_id}.
          </Text>
          <Text size="sm">
            Бот уберёт аккаунт из чатов клубов, ВК нужно будет привязать заново через /vk.
          </Text>
        </Stack>
      ),
      labels: { confirm: 'Сбросить', cancel: 'Отмена' },
      confirmProps: { color: 'red' },
      onConfirm: () => {
        unlink.mutate({ userId: user.id });
      },
    });
  };
}

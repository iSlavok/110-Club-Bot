import { ActionIcon, Anchor, Group, Table, Text, TextInput, Tooltip } from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { IconLinkOff, IconSearch } from '@tabler/icons-react';
import { useState } from 'react';

import { usePermission } from '@/entities/session';
import { BotBlockedBadge, TelegramLink } from '@/entities/user';
import { useUnlinkVkConfirm } from '@/features/user';
import { getExportUsersUrl, useListUsersInfinite } from '@/shared/api';
import { formatDateTime } from '@/shared/lib/dates';
import { infinitePage, PER_PAGE, useInfinitePage } from '@/shared/lib/infinite-page';
import { DownloadButton } from '@/shared/ui/DownloadButton';
import { InfiniteList } from '@/shared/ui/InfiniteList';
import { PageHeader } from '@/shared/ui/PageHeader';

export function UsersPage() {
  const [search, setSearch] = useState('');
  const [debounced] = useDebouncedValue(search.trim(), 300);
  const query = useListUsersInfinite(
    { per_page: PER_PAGE, q: debounced || undefined },
    infinitePage,
  );
  const users = useInfinitePage(query);
  const canUnlink = usePermission('users.vk_unlink');
  const confirmUnlink = useUnlinkVkConfirm();

  return (
    <>
      <PageHeader
        title="Пользователи бота"
        actions={<DownloadButton href={getExportUsersUrl({ q: debounced || undefined })} />}
      />
      <InfiniteList
        list={users}
        emptyText="Никого не нашли"
        filters={
          <TextInput
            w={420}
            maw="100%"
            leftSection={<IconSearch size={16} />}
            placeholder="Имя, username, Telegram или VK ID"
            aria-label="Поиск"
            value={search}
            onChange={(event) => {
              setSearch(event.currentTarget.value);
            }}
          />
        }
      >
        {(items) => (
          // Fixed layout: columns keep their width as more pages load instead of following the longest name.
          <Table.ScrollContainer minWidth={760}>
            <Table verticalSpacing="sm" layout="fixed" style={{ overflowWrap: 'anywhere' }}>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>Имя</Table.Th>
                  <Table.Th w={240}>Telegram</Table.Th>
                  <Table.Th w={150}>ВК</Table.Th>
                  <Table.Th w={140}>ВК привязан</Table.Th>
                  <Table.Th w={140}>Первый /start</Table.Th>
                  {canUnlink && <Table.Th w={56} />}
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {items.map((user) => (
                  <Table.Tr key={user.id}>
                    <Table.Td fw={500}>
                      <Group gap="xs" wrap="nowrap">
                        {user.full_name}
                        {user.bot_blocked_at && <BotBlockedBadge blockedAt={user.bot_blocked_at} />}
                      </Group>
                    </Table.Td>
                    <Table.Td>
                      {user.tg_username ? (
                        <TelegramLink username={user.tg_username} />
                      ) : (
                        <Text c="dimmed">{user.tg_id}</Text>
                      )}
                    </Table.Td>
                    <Table.Td>
                      {user.vk_id ? (
                        <Anchor
                          href={`https://vk.com/id${user.vk_id}`}
                          target="_blank"
                          rel="noreferrer"
                        >
                          id{user.vk_id}
                        </Anchor>
                      ) : (
                        <Text c="dimmed">не привязан</Text>
                      )}
                    </Table.Td>
                    <Table.Td>
                      {user.vk_linked_at ? (
                        formatDateTime(user.vk_linked_at)
                      ) : (
                        <Text c="dimmed">—</Text>
                      )}
                    </Table.Td>
                    <Table.Td>{formatDateTime(user.created_at)}</Table.Td>
                    {canUnlink && (
                      <Table.Td>
                        {user.vk_id !== null && (
                          <Group justify="flex-end">
                            <Tooltip label="Сбросить привязку ВК">
                              <ActionIcon
                                variant="subtle"
                                color="red"
                                aria-label="Сбросить привязку ВК"
                                onClick={() => {
                                  confirmUnlink(user);
                                }}
                              >
                                <IconLinkOff size={18} />
                              </ActionIcon>
                            </Tooltip>
                          </Group>
                        )}
                      </Table.Td>
                    )}
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
      </InfiniteList>
    </>
  );
}

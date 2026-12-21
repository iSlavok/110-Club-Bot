import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import type { Permission, UserResponse } from '@/shared/api';
import { makeAdmin, meHandler, pageOf } from '@/test/fixtures';
import { renderWithProviders } from '@/test/render';
import { server } from '@/test/server';

import { UsersPage } from './UsersPage';

const ANNA: UserResponse = {
  id: 1,
  tg_id: 111,
  tg_username: 'anna',
  full_name: 'Анна Белова',
  vk_id: 42,
  vk_linked_at: '2026-09-02T09:00:00Z',
  bot_blocked_at: '2026-09-03T09:00:00Z',
  created_at: '2026-09-01T09:00:00Z',
};

const BORIS: UserResponse = {
  ...ANNA,
  id: 2,
  tg_id: 222,
  tg_username: 'boris',
  full_name: 'Борис',
  vk_id: null,
  vk_linked_at: null,
  bot_blocked_at: null,
};

function renderUsers(...permissions: Permission[]) {
  server.use(
    meHandler(makeAdmin('users.view', ...permissions)),
    http.get('/api/v1/users', ({ request }) => pageOf([ANNA, BORIS], request)),
  );
  renderWithProviders(<UsersPage />);
}

describe('UsersPage', () => {
  it('searches users on the server', async () => {
    server.use(
      meHandler(makeAdmin('users.view')),
      http.get('/api/v1/users', ({ request }) => {
        const q = new URL(request.url).searchParams.get('q');
        const items = q === 'анна' ? [ANNA] : [];
        return HttpResponse.json({
          items,
          page: 1,
          per_page: 50,
          total_items: items.length,
          total_pages: 1,
        });
      }),
    );
    renderWithProviders(<UsersPage />);

    expect(await screen.findByText('Никого не нашли')).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('Поиск'), 'анна');

    expect(await screen.findByText('Анна Белова')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'id42' })).toHaveAttribute(
      'href',
      'https://vk.com/id42',
    );
    expect(screen.getByText('02.09.2026 12:00')).toBeInTheDocument();
    expect(screen.getByText('заблокировал бота')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '@anna' })).toHaveAttribute('title', '@anna');
    expect(screen.getByRole('link', { name: 'Скачать .xlsx' })).toHaveAttribute(
      'href',
      '/api/v1/users/export?q=%D0%B0%D0%BD%D0%BD%D0%B0',
    );
  });

  it('resets the VK link of a user after confirmation', async () => {
    let unlinked = false;
    renderUsers('users.vk_unlink');
    server.use(
      http.post('/api/v1/users/1/vk/unlink', () => {
        unlinked = true;
        return HttpResponse.json({ ...ANNA, vk_id: null, vk_linked_at: null });
      }),
    );

    // Only Anna has a VK: findByRole would throw on a second button.
    await userEvent.click(await screen.findByRole('button', { name: 'Сбросить привязку ВК' }));
    const confirm = await screen.findByRole('dialog', { name: 'Сбросить привязку ВК?' });
    expect(within(confirm).getByText('Анна Белова, id42.')).toBeInTheDocument();
    await userEvent.click(within(confirm).getByRole('button', { name: 'Сбросить' }));

    await waitFor(() => {
      expect(unlinked).toBe(true);
    });
    expect(await screen.findByText('Привязка ВК сброшена')).toBeInTheDocument();
  });

  it('hides the VK reset without the permission', async () => {
    renderUsers();

    expect(await screen.findByText('Анна Белова')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Сбросить привязку ВК' })).not.toBeInTheDocument();
  });
});

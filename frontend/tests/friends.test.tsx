import React from 'react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NextIntlClientProvider } from 'next-intl'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import FriendsPage from '@/app/dashboard/friends/page'
import FriendInvitePage from '@/app/invite/friend/page'

vi.unmock('next-intl')
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { accessToken: 'token' }, status: 'authenticated' }),
}))
const push = vi.fn()
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams('token=tok-123'),
  usePathname: () => '/',
}))

const catalog = (namespace: string) =>
  JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
const messages = { friends: catalog('friends'), common: catalog('common'), errors: catalog('errors') }

function json(body: unknown, status = 200) {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

type Route = (init: RequestInit) => Response
function mockApi(routes: Record<string, Route>) {
  global.fetch = vi.fn((url: string, init: RequestInit = {}) => {
    const key = `${init.method ?? 'GET'} ${url}`
    const route = routes[key]
    return Promise.resolve(route ? route(init) : json({ detail: `unmocked ${key}` }, 500))
  }) as unknown as typeof fetch
}

function renderWithProviders(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="en" messages={messages}>
        {ui}
      </NextIntlClientProvider>
    </QueryClientProvider>,
  )
}

const INVITE = {
  id: 'inv1',
  token: 'tok-abc',
  expires_at: '2026-12-23T12:00:00Z',
  created_at: '2026-12-16T12:00:00Z',
}

describe('Friends page', () => {
  beforeEach(() => vi.clearAllMocks())

  it('creates an invite link and shows it ready to copy', async () => {
    let invites: (typeof INVITE)[] = []
    mockApi({
      'GET /api/v1/friends': () => json([]),
      'GET /api/v1/friends/invites': () => json(invites),
      'GET /api/v1/health/features': () => json({ ai_ui_enabled: true }),
      'POST /api/v1/friends/invites': () => {
        invites = [INVITE]
        return json(INVITE, 201)
      },
    })
    renderWithProviders(<FriendsPage />)

    expect(await screen.findByText(messages.friends.list.empty)).toBeInTheDocument()
    fireEvent.click(screen.getByText(messages.friends.invite.create))

    expect(await screen.findByText(/\/invite\/friend\?token=tok-abc$/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: messages.friends.copyLink })).toBeInTheDocument()
  })

  it('removes a friend after confirming', async () => {
    let friends = [{ id: 'ana', display_name: 'Ana', avatar_url: null, since: '2026-12-01T00:00:00Z' }]
    mockApi({
      'GET /api/v1/friends': () => json(friends),
      'GET /api/v1/friends/invites': () => json([]),
      'GET /api/v1/health/features': () => json({ ai_ui_enabled: true }),
      'DELETE /api/v1/friends/ana': () => {
        friends = []
        return json(undefined, 204)
      },
    })
    renderWithProviders(<FriendsPage />)

    fireEvent.click(await screen.findByRole('button', { name: 'Remove Ana' }))
    fireEvent.click(await screen.findByRole('button', { name: messages.common.remove }))

    expect(await screen.findByText(messages.friends.list.empty)).toBeInTheDocument()
  })
})

describe('Friend invite page', () => {
  beforeEach(() => vi.clearAllMocks())

  it('says what accepting means and accepts the link', async () => {
    mockApi({
      'POST /api/v1/friends/invites/preview': () =>
        json({
          inviter: { id: 'diego', display_name: 'Diego', avatar_url: null, since: null },
          already_friends: false,
          own_invite: false,
        }),
      'POST /api/v1/friends/accept': () =>
        json({ id: 'diego', display_name: 'Diego', avatar_url: null, since: null }),
    })
    renderWithProviders(<FriendInvitePage />)

    expect(await screen.findByText('Diego invited you to be friends')).toBeInTheDocument()
    expect(screen.getByText(/Neither of you sees the other's clothes/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: messages.friends.accept.button }))

    await waitFor(() => expect(push).toHaveBeenCalledWith('/dashboard/friends'))
    const accept = vi.mocked(global.fetch).mock.calls.find(([url]) => url === '/api/v1/friends/accept')
    expect(JSON.parse((accept![1] as RequestInit).body as string)).toEqual({ token: 'tok-123' })
  })

  it('explains a dead link', async () => {
    mockApi({
      'POST /api/v1/friends/invites/preview': () =>
        json({ detail: 'gone', error_code: 'FRIEND_INVITE_INVALID' }, 404),
    })
    renderWithProviders(<FriendInvitePage />)

    expect(await screen.findByText(messages.errors.FRIEND_INVITE_INVALID)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: messages.friends.accept.button })).not.toBeInTheDocument()
  })

  it('does not offer to accept your own link', async () => {
    mockApi({
      'POST /api/v1/friends/invites/preview': () =>
        json({
          inviter: { id: 'me', display_name: 'Me', avatar_url: null, since: null },
          already_friends: false,
          own_invite: true,
        }),
    })
    renderWithProviders(<FriendInvitePage />)

    expect(await screen.findByText(messages.friends.accept.ownLink)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: messages.friends.accept.button })).not.toBeInTheDocument()
  })
})

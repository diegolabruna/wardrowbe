import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ShoppingCheckPage from '@/app/dashboard/shopping/page'
import type { ShoppingCheckResult, ShoppingRecipient } from '@/lib/hooks/use-shopping'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const owned = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  type: 'sweater',
  subtype: null,
  name: null,
  brand: null,
  primary_color: 'navy',
  image_url: `/api/v1/images/${id}.jpg`,
  thumbnail_url: `/api/v1/images/${id}_thumb.jpg`,
  wear_count: 0,
  last_worn_at: null,
  ...extra,
})

const RESULT: ShoppingCheckResult = {
  detected: {
    type: 'sweater',
    subtype: 'crew-neck',
    primary_color: 'navy',
    colors: ['navy'],
    pattern: 'solid',
    material: 'wool',
    style: [],
    formality: 'casual',
    season: [],
  },
  matches: [
    { item: owned('twin', { name: 'Navy jumper', wear_count: 12 }), similarity: 93, level: 'same', reason: 'Same knit and colour' },
  ],
  pairs_with: [owned('jeans', { type: 'jeans', primary_color: 'blue' })],
  verdict: 'skip',
  summary: 'You already own a navy crew-neck.',
  visual_check: true,
  wardrobe_size: 20,
  recipient: null,
}

const MAMA: ShoppingRecipient = { id: 'mama', display_name: 'Mamá', avatar_url: null, relation: 'family' }
const ANA: ShoppingRecipient = { id: 'ana', display_name: 'Ana', avatar_url: null, relation: 'friend' }

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

/** Answers the recipients list and the check; anything else gets `other`. */
function mockApi({
  check = RESULT as unknown,
  recipients = [] as ShoppingRecipient[],
  other = (_url: string) => json({}),
} = {}) {
  global.fetch = vi.fn((url: string) => {
    if (url === '/api/v1/shopping/recipients') return Promise.resolve(json(recipients))
    if (url === '/api/v1/shopping/check') {
      return Promise.resolve(check instanceof Response ? check : json(check))
    }
    return Promise.resolve(other(url))
  }) as unknown as typeof fetch
}

function checkCalls() {
  return vi
    .mocked(global.fetch)
    .mock.calls.filter(([url]) => url === '/api/v1/shopping/check') as [string, RequestInit][]
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(
    <QueryClientProvider client={client}>
      <ShoppingCheckPage />
    </QueryClientProvider>
  )
  const camera = view.container.querySelector('input[capture]') as HTMLInputElement
  return { ...view, camera }
}

const photo = () => new File([new Uint8Array([1, 2, 3])], 'IMG_0001.jpg', { type: 'image/jpeg' })

describe('Shopping check page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    URL.createObjectURL = vi.fn(() => 'blob:preview')
    URL.revokeObjectURL = vi.fn()
  })

  it('opens the rear camera and shows the verdict, the twin and what it pairs with', async () => {
    mockApi()
    const { camera } = renderPage()

    expect(camera.getAttribute('capture')).toBe('environment')
    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('verdict.skip')).toBeInTheDocument()
    expect(screen.getByText('You already own a navy crew-neck.')).toBeInTheDocument()
    expect(screen.getByText('Navy jumper')).toBeInTheDocument()
    expect(screen.getByText('Same knit and colour')).toBeInTheDocument()
    expect(screen.getByText('level.same')).toBeInTheDocument()
    expect(screen.getByText('pairsTitle')).toBeInTheDocument()
    expect(screen.queryByText('tagsOnly')).not.toBeInTheDocument()

    const links = screen.getAllByRole('link').map((a) => a.getAttribute('href'))
    expect(links).toContain('/dashboard/wardrobe?item=twin')
    expect(links).toContain('/dashboard/wardrobe?item=jeans')

    const [[, init]] = checkCalls()
    expect(init.method).toBe('POST')
    expect((init.body as FormData).get('image')).toBeInstanceOf(File)
    expect((init.body as FormData).get('for_user_id')).toBeNull()
    expect(screen.getByText('boughtIt')).toBeInTheDocument()
  })

  it('says when the answer comes from the tags alone', async () => {
    mockApi({ check: { ...RESULT, visual_check: false, summary: null, verdict: 'consider' } })
    const { camera } = renderPage()

    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('verdict.consider')).toBeInTheDocument()
    expect(screen.getByText('tagsOnly')).toBeInTheDocument()
  })

  it('points an empty wardrobe at the wardrobe page', async () => {
    mockApi({ check: { ...RESULT, matches: [], pairs_with: [], verdict: 'buy', wardrobe_size: 0 } })
    const { camera } = renderPage()

    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('emptyWardrobe')).toBeInTheDocument()
    expect(screen.queryByText('matchesTitle')).not.toBeInTheDocument()
  })

  it('shows the server error and keeps the camera buttons', async () => {
    mockApi({ check: json({ detail: 'No garment', error_code: 'NO_GARMENT_DETECTED' }, 422) })
    const { camera } = renderPage()

    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByText('takePhoto')).toBeInTheDocument()
  })

  it('adds the photographed garment to the wardrobe after buying it', async () => {
    mockApi({ other: (url) => (url === '/api/v1/items' ? json({ id: 'new' }, 201) : json({})) })
    const { camera } = renderPage()
    const original = photo()

    fireEvent.change(camera, { target: { files: [original] } })
    fireEvent.click(await screen.findByText('boughtIt'))

    await waitFor(() => expect(screen.getByText('added')).toBeInTheDocument())
    const call = vi.mocked(global.fetch).mock.calls.find(([url]) => url === '/api/v1/items')
    expect(call).toBeDefined()
    expect(((call![1] as RequestInit).body as FormData).get('image')).toEqual(original)
  })

  it('offers no picker without family or friends, only a way to invite them', async () => {
    mockApi()
    renderPage()

    expect(await screen.findByText('gift.invite')).toBeInTheDocument()
    expect(screen.queryByRole('radiogroup')).not.toBeInTheDocument()
    expect(screen.getByText('gift.invite').closest('a')?.getAttribute('href')).toBe('/dashboard/friends')
  })

  it("checks a present against a family member's wardrobe and shows what they own", async () => {
    mockApi({
      recipients: [MAMA, ANA],
      check: { ...RESULT, verdict: 'skip', recipient: MAMA },
    })
    const { camera } = renderPage()

    fireEvent.click(await screen.findByRole('radio', { name: /Mamá/ }))
    expect(screen.getByText('gift.familyHint')).toBeInTheDocument()
    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('giftVerdict.skip')).toBeInTheDocument()
    expect(screen.getByText('gift.for')).toBeInTheDocument()
    expect(screen.getByText('gift.matchesTitle')).toBeInTheDocument()
    expect(screen.getByText('Navy jumper')).toBeInTheDocument()
    expect(screen.getByText('gift.pairsTitle')).toBeInTheDocument()
    // Her garments are not in the shopper's wardrobe page, and a present is not theirs to add.
    const links = screen.queryAllByRole('link').map((a) => a.getAttribute('href'))
    expect(links).not.toContain('/dashboard/wardrobe?item=twin')
    expect(screen.queryByText('boughtIt')).not.toBeInTheDocument()

    const [[, init]] = checkCalls()
    expect((init.body as FormData).get('for_user_id')).toBe('mama')
  })

  it("gives only the verdict for a friend, and says their clothes stay private", async () => {
    mockApi({
      recipients: [ANA],
      check: {
        ...RESULT,
        matches: [],
        pairs_with: [],
        wardrobe_size: null,
        verdict: 'buy',
        summary: 'Le va a encantar.',
        recipient: ANA,
      },
    })
    const { camera } = renderPage()

    fireEvent.click(await screen.findByRole('radio', { name: /Ana/ }))
    expect(screen.getByText('gift.friendHint')).toBeInTheDocument()
    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('giftVerdict.buy')).toBeInTheDocument()
    expect(screen.getByText('Le va a encantar.')).toBeInTheDocument()
    expect(screen.getByText('gift.friendPrivate')).toBeInTheDocument()
    expect(screen.queryByText('matchesTitle')).not.toBeInTheDocument()
    expect(screen.queryByText('gift.matchesTitle')).not.toBeInTheDocument()
    expect(screen.queryByText('boughtIt')).not.toBeInTheDocument()
  })

  it("says when a friend's wardrobe is empty", async () => {
    mockApi({
      recipients: [ANA],
      check: { ...RESULT, matches: [], pairs_with: [], wardrobe_size: 0, verdict: 'buy', recipient: ANA },
    })
    const { camera } = renderPage()

    fireEvent.click(await screen.findByRole('radio', { name: /Ana/ }))
    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('gift.emptyWardrobe')).toBeInTheDocument()
    expect(screen.queryByText('gift.friendPrivate')).not.toBeInTheDocument()
  })

  it('checks the same photo again for whoever is picked next', async () => {
    mockApi({ recipients: [ANA] })
    const { camera } = renderPage()

    await screen.findByRole('radiogroup')
    fireEvent.change(camera, { target: { files: [photo()] } })
    await screen.findByText('verdict.skip')
    fireEvent.click(screen.getByRole('radio', { name: /Ana/ }))

    await waitFor(() => expect(checkCalls()).toHaveLength(2))
    expect((checkCalls()[0][1].body as FormData).get('for_user_id')).toBeNull()
    expect((checkCalls()[1][1].body as FormData).get('for_user_id')).toBe('ana')
    expect(screen.getByRole('radio', { name: /Ana/ })).toHaveAttribute('aria-checked', 'true')
  })
})

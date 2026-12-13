import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ShoppingCheckPage from '@/app/dashboard/shopping/page'
import type { ShoppingCheckResult } from '@/lib/hooks/use-shopping'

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
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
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
    global.fetch = vi.fn(() => Promise.resolve(json(RESULT))) as unknown as typeof fetch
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

    const [url, init] = vi.mocked(global.fetch).mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/v1/shopping/check')
    expect(init.method).toBe('POST')
    expect((init.body as FormData).get('image')).toBeInstanceOf(File)
  })

  it('says when the answer comes from the tags alone', async () => {
    global.fetch = vi.fn(() =>
      Promise.resolve(json({ ...RESULT, visual_check: false, summary: null, verdict: 'consider' }))
    ) as unknown as typeof fetch
    const { camera } = renderPage()

    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('verdict.consider')).toBeInTheDocument()
    expect(screen.getByText('tagsOnly')).toBeInTheDocument()
  })

  it('points an empty wardrobe at the wardrobe page', async () => {
    global.fetch = vi.fn(() =>
      Promise.resolve(json({ ...RESULT, matches: [], pairs_with: [], verdict: 'buy', wardrobe_size: 0 }))
    ) as unknown as typeof fetch
    const { camera } = renderPage()

    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByText('emptyWardrobe')).toBeInTheDocument()
    expect(screen.queryByText('matchesTitle')).not.toBeInTheDocument()
  })

  it('shows the server error and keeps the camera buttons', async () => {
    global.fetch = vi.fn(() =>
      Promise.resolve(json({ detail: 'No garment', error_code: 'NO_GARMENT_DETECTED' }, 422))
    ) as unknown as typeof fetch
    const { camera } = renderPage()

    fireEvent.change(camera, { target: { files: [photo()] } })

    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByText('takePhoto')).toBeInTheDocument()
  })

  it('adds the photographed garment to the wardrobe after buying it', async () => {
    global.fetch = vi.fn((url: string) =>
      Promise.resolve(url === '/api/v1/items' ? json({ id: 'new' }, 201) : json(RESULT))
    ) as unknown as typeof fetch
    const { camera } = renderPage()
    const original = photo()

    fireEvent.change(camera, { target: { files: [original] } })
    fireEvent.click(await screen.findByText('boughtIt'))

    await waitFor(() => expect(screen.getByText('added')).toBeInTheDocument())
    const call = vi.mocked(global.fetch).mock.calls.find(([url]) => url === '/api/v1/items')
    expect(call).toBeDefined()
    expect(((call![1] as RequestInit).body as FormData).get('image')).toEqual(original)
  })
})

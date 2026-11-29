import { describe, expect, it } from 'vitest'
import { discoveryQueue } from '../lib/playlistDiscovery'

const song = (i) => ({ artist: 'Artist', title: String(i), file: String(i) })
const list = Array.from({ length: 9 }, (_, i) => song(i + 1))

describe('playlist discovery queue', () => {
  it('inserts one distinct suggestion after each group of three originals', () => {
    const candidates = [song(1), song('a'), song('a'), song('b')]
    const mixed = discoveryQueue(list, candidates, 0)
    expect(mixed.map((t) => t.title).join(' ')).toBe('1 2 3 a 4 5 6 b 7 8 9')
    expect(mixed.filter((t) => !t.discovery)).toEqual(list)
    expect(list).toHaveLength(9)
  })

  it('counts from activation and skips missed slots if results arrive late', () => {
    expect(
      discoveryQueue(list, [song('x')], 2)
        .map((t) => t.title)
        .join(' ')
    ).toBe('1 2 3 4 5 x 6 7 8 9')
    expect(
      discoveryQueue(list, [song('x')], 5, 2)
        .map((t) => t.title)
        .join(' ')
    ).toBe('1 2 3 4 5 6 7 8 x 9')
    expect(discoveryQueue(list, [song('x')], 7)).toEqual(list)
  })

  it('preserves past positions and original repeats', () => {
    const original = [...list, list[0]]
    const mixed = discoveryQueue(original, [song('a')], 3)
    expect(mixed.map((t) => t.title).join(' ')).toBe('1 2 3 4 5 6 a 7 8 9 1')
  })

  it('deduplicates by recording ID and by path and limits a session to 50', () => {
    const candidates = [
      { ...song('x'), file: '1' },
      { ...song('a'), video_id: 'same' },
      { ...song('b'), video_id: 'same' },
    ]
    expect(
      discoveryQueue(list, candidates, 0)
        .filter((t) => t.discovery)
        .map((t) => t.title)
    ).toEqual(['a'])
    const many = Array.from({ length: 150 }, (_, i) => song(i + 100))
    const pool = Array.from({ length: 80 }, (_, i) => song(i + 300))
    expect(
      discoveryQueue(many, pool, 0).filter((t) => t.discovery)
    ).toHaveLength(50)
  })
})

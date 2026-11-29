// Keep the user's original order, including any intentional repeats.
import { songKey } from './library'

export function discoveryQueue(
  originals,
  candidates,
  currentIndex,
  startIndex = currentIndex
) {
  const identities = new Set(originals.map((t) => songKey(t.artist, t.title)))
  const files = new Set(originals.map((t) => t.file).filter(Boolean))
  const videos = new Set()
  const fresh = []
  for (const track of candidates) {
    const key = songKey(track.artist, track.title)
    if (
      !track.title ||
      identities.has(key) ||
      (track.file && files.has(track.file)) ||
      (track.video_id && videos.has(track.video_id))
    )
      continue
    identities.add(key)
    if (track.file) files.add(track.file)
    if (track.video_id) videos.add(track.video_id)
    fresh.push({ ...track, discovery: true })
    if (fresh.length === 30) break
  }
  const queue = []
  let used = 0
  originals.forEach((track, i) => {
    queue.push(track)
    const played = i - startIndex + 1
    if (
      i >= currentIndex &&
      played >= 3 &&
      played % 3 === 0 &&
      used < fresh.length
    ) {
      queue.push(fresh[used++])
    }
  })
  return queue
}

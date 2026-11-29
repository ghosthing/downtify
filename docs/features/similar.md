---
icon: lucide/sparkles
---

# Similar

**Similar** finds tracks that sound like one you name, from YouTube Music's own radio mix — what YouTube plays after your track. No API key, no setup.

## How to use it

Open **Similar** from the sidebar (under **Charts**, or the **More** sheet on phones). Type the **Artist** or the **Track** (either one is enough — a bare artist seeds from its top hit), then **Find similar**:

You don't have to type, either: every track row in the app carries a **Similar** button (the wand icon next to the download button, filled like it on Search, Charts and Discover — in Top songs and pasted links it is a ghost icon, and a context-menu item on Library, Album, Artist and Playlist tracks). It opens this page already searching for that track. Search results also play in full straight from the row, without downloading anything.

- **Play in full** — tap the cover and the track streams from this server straight into the built-in player, downloaded or not.
- **Download** — every row already carries its video and downloads straight away: Downtify queues the match through the same [matching pipeline](../how-it-works.md) every other download uses. From then on the row shows that download's progress, and a check once the song is in your library.
- **Endless list** — scrolling to the end loads the next page from the last track's own mix, and playback past the last row keeps the queue growing the same way, without end.

## Playlist discovery mix

Select **Discovery mix** on a playlist to mix suggestions into the web player's queue. The current playlist track counts as the first original when you enable discovery during ordered playback. The earliest suggestion is the fourth item, after three originals. Each later suggestion also follows three originals. A late recommendation waits for the next eligible slot. If fewer than three originals remain, no suggestion is inserted.

Discovery remembers each playlist’s recommendations and downloaded audio across restarts. Opening a playlist compares its file membership (including repeated tracks) with its last visit. A membership change releases that playlist’s old cache; editing while listening leaves the active mix intact. Other playlists can still use audio they share with it.

In **Settings → Discovery mix**, set the number of suggestions to preload per playlist (1–50, initially 10) and the total audio budget in MiB (initially 1024). Storage usage counts each completed recording once. At capacity, each new recording replaces the oldest cached recording, with more removed if necessary to fit a larger file. A pass never evicts a recording it just added. Oversized or unavailable recordings don’t trigger another automatic pass. **Clear discovery cache** discards cached recommendations and discovery audio, keeping songs saved to the library.

Recommendations belong to the signed-in account even on a shared playlist. Matching library audio or a cached recording supplies playback and saving. In Settings → Downloads & files → Pacing, the server download speed in KiB/s is shared by simultaneous Downtify media transfers, including manual imports. Zero means unlimited. Independent download services such as slskd and Deemix manage their own network connections.

Turn discovery off to remove upcoming suggestions. The saved playlist changes only when you choose a destination from **+** on a suggestion in **Up next**. Choose the current playlist, pick another writable playlist, or create a named playlist with the song. The same menu works while the suggestion is playing. Saving reuses a local track or imports the stream cache into the library. Adding the saved suggestion to another playlist reuses that file. **×** removes an upcoming item from the playback queue.

## API

See [`GET /api/similar/tracks`](../api-reference.md#get-apisimilartracks) in the API Reference.

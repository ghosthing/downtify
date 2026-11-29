<template>
  <UiModal
    :open="!!mode"
    :title="
      mode === 'new' ? t('playlists.createTitle') : t('similar.addToOther')
    "
    :description="track?.title"
    @close="mode = ''"
  >
    <form class="flex flex-col gap-4" @submit.prevent="submit">
      <UiInput
        v-if="mode === 'new'"
        v-model="name"
        :label="t('playlists.name')"
      />
      <UiSelect
        v-else
        v-model="name"
        :label="t('playlists.addTo')"
        :options="choices"
        block
      />
      <UiButton
        type="submit"
        variant="primary"
        :disabled="!name.trim()"
        :loading="track?.discoverySave?.busy"
      >
        {{ mode === 'new' ? t('playlists.create') : t('playlists.addTo') }}
      </UiButton>
    </form>
  </UiModal>
</template>

<script setup>
import { computed, ref } from 'vue'
import UiButton from '../ui/UiButton.vue'
import UiInput from '../ui/UiInput.vue'
import UiSelect from '../ui/UiSelect.vue'
import UiModal from '../ui/UiModal.vue'
import API from '/src/model/api'
import { useLibrary } from '/src/model/library'
import { useUi } from '/src/model/ui'
import { useI18n } from '/src/i18n'

const { t } = useI18n()
const library = useLibrary()
const ui = useUi()
const track = ref(null)
const mode = ref('')
const name = ref('')
const choices = computed(() =>
  library.playlists.value
    .filter(
      (p) =>
        !p.liked &&
        (p.mine || p.canEditTracks) &&
        p.name !== track.value?.discoverySave?.name &&
        !track.value?.discoverySave?.saved.includes(p.name)
    )
    .map((p) => ({ value: p.name, label: p.title }))
)

function choose(song, action) {
  track.value = song
  mode.value = action === 'current' ? '' : action
  name.value = action === 'existing' ? choices.value[0]?.value || '' : ''
  if (action === 'current') void save(song, song.discoverySave.name, false)
}

function submit() {
  if (name.value.trim())
    void save(track.value, name.value.trim(), mode.value === 'new')
}

async function save(song, name, create) {
  const target = song.discoverySave
  if (target.busy) return
  target.busy = true
  try {
    const { data } = await API.saveDiscoveryTrack({
      name,
      create,
      file: target.file || song.file || '',
      video_id: song.video_id || '',
      title: song.title,
      artist: song.artist,
      album: song.album,
      explicit: Boolean(song.explicit),
    })
    target.file = data.file
    target.saved.push(data.name)
    const title = library.findPlaylist(data.name)?.title || data.name
    ui.toast(t('playlists.added', { count: 1, name: title }))
    if (track.value === song) mode.value = ''
    await library.refreshPlaylists()
    library.refreshSoon()
  } catch (err) {
    ui.toast(err?.response?.data?.detail || err.message, { kind: 'error' })
  } finally {
    target.busy = false
  }
}
defineExpose({ choose })
</script>

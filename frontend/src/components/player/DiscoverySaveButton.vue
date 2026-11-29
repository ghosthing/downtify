<template>
  <UiMenu
    v-if="track.discovery"
    :items="items"
    icon="plus"
    size="sm"
    :label="t('playlists.addTo')"
  >
    <template #trigger>
      <button
        type="button"
        class="inline-flex size-8 shrink-0 items-center justify-center rounded-full text-white/80 hover:bg-white/10"
        :title="t('playlists.addTo')"
        :aria-label="t('playlists.addTo')"
        aria-haspopup="menu"
        :disabled="state?.busy"
        :aria-busy="state?.busy || undefined"
      >
        <span
          v-if="state?.busy"
          class="size-4 animate-spin rounded-full border-2 border-current border-r-transparent"
        />
        <AppIcon v-else name="plus" :size="17" />
      </button>
    </template>
  </UiMenu>
</template>

<script setup>
import { computed } from 'vue'
import AppIcon from '../ui/AppIcon.vue'
import UiMenu from '../ui/UiMenu.vue'
import { useLibrary } from '/src/model/library'
import { useI18n } from '/src/i18n'

const props = defineProps({ track: { type: Object, required: true } })
const emit = defineEmits(['choose'])
const { t } = useI18n()
const library = useLibrary()
const state = computed(() => props.track.discoverySave)
const items = computed(() => {
  const status = state.value
  const source = library.findPlaylist(status?.name)
  const writable =
    source && (source.mine || source.canEditTracks) && !source.liked
  return [
    {
      label: t('similar.addToNamed', { name: source?.title || '' }),
      icon: 'playlist',
      hidden: !writable,
      checked: status?.saved.includes(source?.name),
      disabled: status?.busy || status?.saved.includes(source?.name),
      action: () => emit('choose', props.track, 'current'),
    },
    {
      label: t('similar.addToOther'),
      icon: 'playlist',
      disabled:
        status?.busy ||
        !library.playlists.value.some(
          (p) =>
            p.name !== source?.name &&
            !p.liked &&
            (p.mine || p.canEditTracks) &&
            !status?.saved.includes(p.name)
        ),
      action: () => emit('choose', props.track, 'existing'),
    },
    {
      label: t('playlists.new'),
      icon: 'plus',
      disabled: status?.busy,
      action: () => emit('choose', props.track, 'new'),
    },
  ]
})
</script>

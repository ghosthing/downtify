<template>
  <SettingGroup :title="t('similar.playlistDiscovery')">
    <form
      v-if="status"
      class="grid gap-4 px-5 py-4 sm:grid-cols-2"
      @submit.prevent="save"
    >
      <UiInput
        v-model="tracks"
        type="number"
        min="1"
        max="50"
        :label="t('similar.prefetchCount')"
      />
      <UiInput
        v-model="mib"
        type="number"
        min="1"
        max="2147483647"
        :label="t('similar.cacheLimit')"
        suffix="MiB"
      />
      <UiButton
        type="submit"
        variant="primary"
        class="justify-self-start"
        :disabled="busy || !valid || !dirty"
      >
        {{ t('settings.save') }}
      </UiButton>
    </form>
    <SettingRow
      v-if="status"
      :label="t('similar.cacheUsed')"
      :description="
        formatBytes(status.bytes) +
        ' / ' +
        formatBytes(status.mib * 1024 ** 2) +
        ' · ' +
        t('usage.files', { count: status.files })
      "
    >
      <UiButton icon="trash" variant="ghost" :disabled="busy" @click="clear">{{
        t('similar.clearCache')
      }}</UiButton>
    </SettingRow>
    <p v-if="error" class="px-5 py-2 text-danger" role="alert">{{ error }}</p>
  </SettingGroup>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import SettingGroup from './SettingGroup.vue'
import SettingRow from './SettingRow.vue'
import UiButton from '../ui/UiButton.vue'
import UiInput from '../ui/UiInput.vue'
import API from '/src/model/api'
import { formatBytes } from '/src/lib/format'
import { useI18n } from '/src/i18n'

const { t } = useI18n()
const status = ref(null)
const tracks = ref('')
const mib = ref('')
const busy = ref(false)
const error = ref('')
let revision = 0
let timer
let mounted = false
const valid = computed(
  () =>
    Number.isInteger(+tracks.value) &&
    +tracks.value >= 1 &&
    +tracks.value <= 50 &&
    Number.isInteger(+mib.value) &&
    +mib.value >= 1 &&
    +mib.value <= 2147483647
)
const dirty = computed(
  () =>
    +tracks.value !== status.value?.tracks || +mib.value !== status.value?.mib
)
async function update(action, reset) {
  const serial = ++revision
  try {
    const { data } = await action()
    if (serial !== revision) return
    if (reset || !status.value || !dirty.value) {
      tracks.value = String(data.tracks)
      mib.value = String(data.mib)
    }
    status.value = data
    error.value = ''
  } catch (err) {
    if (serial === revision)
      error.value = err?.response?.data?.detail || err.message
  }
}
async function poll() {
  if (!busy.value) await update(API.discoveryCacheSettings.get, false)
  if (mounted) timer = setTimeout(poll, 4000)
}
async function save() {
  if (!valid.value || busy.value) return
  busy.value = true
  try {
    await update(
      () => API.discoveryCacheSettings.save(+tracks.value, +mib.value),
      true
    )
  } finally {
    busy.value = false
  }
}
async function clear() {
  if (busy.value) return
  busy.value = true
  try {
    await update(API.discoveryCacheSettings.clear, false)
  } finally {
    busy.value = false
  }
}
onMounted(() => {
  mounted = true
  void poll()
})
onBeforeUnmount(() => {
  mounted = false
  ++revision
  clearTimeout(timer)
})
</script>

<template>
  <SettingGroup :title="t('similar.playlistDiscovery')">
    <form
      v-if="personal"
      class="grid gap-4 px-5 py-4 sm:grid-cols-2"
      @submit.prevent="run(savePersonal)"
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
        min="0"
        :max="personal.server_mib"
        suffix="MiB"
        :label="t('similar.personalSize')"
        :hint="t('similar.quotaHint', { max: personal.server_mib })"
      />
      <UiInput
        v-model="files"
        type="number"
        min="0"
        max="2147483647"
        :label="t('similar.fileLimit')"
      />
      <UiButton
        type="submit"
        variant="primary"
        class="self-end justify-self-start"
        :disabled="busy || !valid || !dirty"
        >{{ t('settings.save') }}</UiButton
      >
    </form>
    <SettingRow
      v-if="personal"
      :label="t('similar.cacheUsed')"
      :description="usage(personal)"
    >
      <UiButton
        icon="trash"
        variant="ghost"
        :disabled="busy"
        @click="run(api.clear)"
        >{{ t('similar.clearMine') }}</UiButton
      >
    </SettingRow>
  </SettingGroup>
  <SettingGroup v-if="isAdmin && server" :title="t('similar.serverCache')">
    <form
      class="grid gap-4 px-5 py-4 sm:grid-cols-2"
      @submit.prevent="run(saveServer)"
    >
      <UiInput
        v-model="ceiling"
        type="number"
        min="1"
        max="2147483647"
        suffix="MiB"
        :label="t('similar.serverCeiling')"
      />
      <UiButton
        type="submit"
        variant="primary"
        class="self-end justify-self-start"
        :disabled="
          busy || !integer(ceiling, 1, 2147483647) || +ceiling === server.mib
        "
        >{{ t('settings.save') }}</UiButton
      >
    </form>
    <SettingRow :label="t('similar.cacheUsed')" :description="usage(server)">
      <UiButton
        icon="trash"
        variant="ghost"
        :disabled="busy"
        @click="clearAll"
        >{{ t('similar.clearAll') }}</UiButton
      >
    </SettingRow>
  </SettingGroup>
  <p v-if="error" class="px-5 py-2 text-danger" role="alert">{{ error }}</p>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import SettingGroup from './SettingGroup.vue'
import SettingRow from './SettingRow.vue'
import UiButton from '../ui/UiButton.vue'
import UiInput from '../ui/UiInput.vue'
import API from '/src/model/api'
import { useAuth } from '/src/model/auth'
import { useUi } from '/src/model/ui'
import { formatBytes } from '/src/lib/format'
import { useI18n } from '/src/i18n'

const api = API.discoveryCacheSettings
const { isAdmin } = useAuth()
const ui = useUi()
const { t } = useI18n()
const personal = ref(null),
  server = ref(null)
const tracks = ref(''),
  mib = ref(''),
  files = ref(''),
  ceiling = ref('')
const busy = ref(false),
  error = ref('')
let revision = 0,
  timer,
  mounted = false
const integer = (v, min, max) =>
  v !== '' && Number.isInteger(+v) && +v >= min && +v <= max
const valid = computed(
  () =>
    personal.value &&
    integer(tracks.value, 1, 50) &&
    integer(mib.value, 0, personal.value.server_mib) &&
    integer(files.value, 0, 2147483647)
)
const dirty = computed(
  () =>
    personal.value &&
    (+tracks.value !== personal.value.tracks ||
      +mib.value !== personal.value.mib ||
      +files.value !== personal.value.max_files)
)
const usage = (row) =>
  formatBytes(row.bytes) + ' · ' + t('usage.files', { count: row.files })
async function refresh(reset) {
  const id = ++revision
  const [mine, all] = await Promise.all([
    api.get(),
    isAdmin.value ? api.server() : null,
  ])
  if (id !== revision || !mounted) return
  if (reset === 'personal' || !dirty.value) {
    tracks.value = String(mine.data.tracks)
    mib.value = String(mine.data.mib)
    files.value = String(mine.data.max_files)
  }
  if (
    all &&
    (reset === 'server' || !server.value || +ceiling.value === server.value.mib)
  )
    ceiling.value = String(all.data.mib)
  personal.value = mine.data
  server.value = all?.data
  error.value = ''
}
const savePersonal = async () => {
  await api.save(+tracks.value, +mib.value, +files.value)
  return 'personal'
}
const saveServer = async () => {
  await api.saveServer(+ceiling.value)
  return 'server'
}
const report = (err) => {
  error.value = err?.response?.data?.detail || err.message
}
async function run(action) {
  if (busy.value) return
  busy.value = true
  ++revision
  try {
    await refresh(await action())
  } catch (err) {
    report(err)
  } finally {
    busy.value = false
  }
}
async function clearAll() {
  if (
    await ui.confirm({
      title: t('similar.clearAll'),
      body: t('similar.clearAllHint'),
      confirmLabel: t('similar.clearAll'),
      danger: true,
    })
  )
    await run(api.clearAll)
}
async function poll() {
  try {
    if (!busy.value) await refresh()
  } catch (err) {
    report(err)
  }
  if (mounted) timer = setTimeout(poll, 4000)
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

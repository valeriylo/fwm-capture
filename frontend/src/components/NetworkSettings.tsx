import { useEffect, useState } from 'react'
import { Alert, Box, Button, Link, MenuItem, Stack, TextField, Typography } from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { NetworkStatus } from '../types/api'

export function NetworkSettings() {
  const client = useQueryClient()
  const query = useQuery({ queryKey: ['network-settings'], queryFn: api.getNetworkSettings,
    refetchInterval: 3000, retry: false })
  const state = query.data
  const [ssid, setSsid] = useState('CSBS')
  const [password, setPassword] = useState('')
  const [profile, setProfile] = useState('')
  const [review, setReview] = useState<'hotspot' | 'client' | null>(null)
  const [now, setNow] = useState(Date.now)
  const savedSsid = state?.hotspot?.ssid
  const transaction = state?.pending?.transaction_id
  const profiles = state?.client_profiles
  useEffect(() => {
    if (profiles?.length) setProfile(current => profiles.some(item => item.uuid === current) ? current : profiles[0].uuid)
  }, [profiles])
  useEffect(() => {
    if (savedSsid) setSsid(savedSsid)
  }, [savedSsid])
  useEffect(() => {
    if (!transaction) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [transaction])
  const update = (value: NetworkStatus) => client.setQueryData(['network-settings'], value)
  const configure = useMutation({ mutationFn: () => api.configureHotspot(ssid, password),
    onSuccess: value => { update(value); setPassword('') } })
  const change = useMutation({ mutationFn: (mode: 'hotspot' | 'client') => api.switchNetwork(mode, profile),
    onSuccess: value => { update(value); setReview(null); setNow(Date.now()) } })
  const confirm = useMutation({ mutationFn: () => api.confirmNetwork(state!.pending!.transaction_id), onSuccess: update })
  const cancel = useMutation({ mutationFn: () => api.cancelNetwork(state!.pending!.transaction_id), onSuccess: update })
  const busy = configure.isPending || change.isPending || confirm.isPending || cancel.isPending
  const error = configure.error || change.error || confirm.error || cancel.error
  const selected = state?.client_profiles?.find(item => item.uuid === profile)
  const pending = state?.pending
  // A Pi without internet/RTC and the phone can have different wall clocks.
  const remaining = pending ? Math.max(0, Math.ceil(pending.remaining_seconds - Math.max(0, now - query.dataUpdatedAt) / 1000)) : 0
  const connectUrl = (url: string) => `${url}/connection?network=1`
  return <Stack spacing={1.5} component="section" aria-labelledby="network-settings-title" sx={{ mt: 3 }}>
    <Typography id="network-settings-title" variant="subtitle1">Wi-Fi Raspberry</Typography>
    {query.isPending && <Typography role="status">Загрузка состояния Wi-Fi…</Typography>}
    {query.error && <Alert severity="warning">Нет связи с Raspberry. Если режим уже переключается, подключитесь к выбранной сети и откройте CSBS по новому адресу. Без подтверждения прежняя сеть восстановится автоматически.</Alert>}
    {state && !state.available && <Alert severity="info">{state.reason}</Alert>}
    {state?.available && <>
      <Typography variant="body2">Сейчас: {state.mode === 'hotspot' ? 'собственная точка доступа' : state.mode === 'client' ? 'общая Wi-Fi-сеть' : 'подключение не определено'}{state.ssid ? ` · ${state.ssid}` : ''}.</Typography>
      {state.addresses?.length > 0 && <Typography variant="body2" color="text.secondary">Адрес: {state.addresses.join(', ')}</Typography>}
      {!state.managed && <Alert severity="warning">{state.reason}. Для первичной подготовки используйте локальную консоль или Ethernet.</Alert>}
      {state.message && !pending && <Alert severity="info">{state.message}</Alert>}
      {error && <Alert severity="error">{(error as Error).message}</Alert>}
      {pending ? <Stack spacing={1.5}>
        <Alert severity="warning">
          Wi-Fi переключается. Подключитесь к {pending.mode === 'hotspot' ? `сети «${state.hotspot.ssid}»` : 'выбранной общей сети'}, откройте CSBS и нажмите «Подключение работает — сохранить».
          {' '}Без подтверждения Raspberry вернётся в прежнюю сеть через {remaining} с.
        </Alert>
        {pending.mode === 'hotspot'
          ? <Link href={connectUrl(state.hotspot.url)}>Открыть CSBS: {state.hotspot.url}</Link>
          : <>
            <Link href={connectUrl(state.hostname_url)}>Открыть CSBS: {state.hostname_url}</Link>
            {state.client_urls.map(url => <Link key={url} href={connectUrl(url)}>Предыдущий адрес: {url}</Link>)}
            <Typography variant="body2" color="text.secondary">Адрес в общей сети может измениться. Если имя .local не открывается, найдите IP Raspberry в роутере или локальной консоли.</Typography>
          </>}
        <Button variant="contained" onClick={() => confirm.mutate()}
          disabled={busy || query.isError || pending.phase !== 'awaiting_confirmation' || state.active_uuid !== pending.target_uuid || remaining <= 0}>Подключение работает — сохранить</Button>
        <Button variant="outlined" onClick={() => cancel.mutate()} disabled={busy || query.isError}>Вернуться в прежнюю сеть</Button>
      </Stack> : <>
        <Typography variant="body2" color="text.secondary">Один Wi-Fi-адаптер работает в одном режиме. При переключении текущая страница потеряет связь. Запись и движение должны быть остановлены.</Typography>
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', sm: 'repeat(2, minmax(0, 1fr))' }, gap: 1 }}>
          <Button variant={state.mode === 'hotspot' ? 'contained' : 'outlined'}
            disabled={busy || !state.managed || !state.hotspot.configured || state.mode === 'hotspot'}
            onClick={() => { setReview('hotspot'); change.reset() }}>Раздавать Wi-Fi</Button>
          <Button variant={state.mode === 'client' ? 'contained' : 'outlined'} disabled={busy || !state.managed || !selected || state.active_uuid === profile}
            onClick={() => { setReview('client'); change.reset() }}>Подключиться к общей сети</Button>
        </Box>
        <TextField select fullWidth label="Сохранённая общая сеть" value={profile} disabled={busy || !state.managed}
          onChange={event => { setProfile(event.target.value); setReview(null) }}>
          <MenuItem value="" disabled>Выберите сеть</MenuItem>
          {state.client_profiles.map(item => <MenuItem key={item.uuid} value={item.uuid}>{item.ssid || item.name}</MenuItem>)}
        </TextField>
        {state.client_profiles.length === 0 && <Typography variant="body2" color="text.secondary">Нет сохранённых общих сетей. Первое подключение подготовьте через локальную консоль.</Typography>}
        {review && <Alert severity="warning" action={null}>
          Переключить Raspberry {review === 'hotspot' ? `в точку доступа «${state.hotspot.ssid}»` : `в сеть «${selected?.ssid || selected?.name}»`}?
          {' '}Через 5 секунд Wi-Fi отключится. На подключение и подтверждение будет 3 минуты.
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ mt: 1 }}>
            <Button variant="contained" disabled={busy} onClick={() => change.mutate(review)}>Переключить Wi-Fi</Button>
            <Button disabled={busy} onClick={() => setReview(null)}>Отмена</Button>
          </Stack>
        </Alert>}
        {state.mode !== 'hotspot' && <Stack spacing={1.5} sx={{ pt: 1 }}>
          <Typography variant="subtitle2">Своя точка доступа</Typography>
          <TextField label="Имя Wi-Fi-сети" value={ssid} disabled={busy} onChange={event => setSsid(event.target.value)} fullWidth />
          <TextField label={state.hotspot.configured ? 'Новый пароль точки доступа' : 'Пароль точки доступа'} type="password" value={password}
            disabled={busy} autoComplete="new-password" onChange={event => setPassword(event.target.value)}
            helperText="8–63 печатных ASCII-символа. Пароль не отображается после сохранения." fullWidth />
          <Button variant="outlined" disabled={busy || !ssid.trim() || password.length < 8 || password.length > 63}
            onClick={() => configure.mutate()}>Сохранить точку доступа без переключения</Button>
          <Typography variant="body2" color="text.secondary">После включения подключитесь к этой сети и откройте {state.hotspot.url}. Интернет не требуется; автоматического открытия страницы нет.</Typography>
        </Stack>}
      </>}
    </>}
  </Stack>
}

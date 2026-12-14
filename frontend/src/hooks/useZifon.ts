import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import type { ZifonStatus } from '../types/api'

export function useZifon() {
  const client = useQueryClient()
  const [error, setError] = useState<string | null>(null)
  const query = useQuery({ queryKey: ['zifon-status'], queryFn: api.getZifonStatus, refetchInterval: 250 })
  const mutation = useMutation({
    mutationFn: (action: () => Promise<ZifonStatus>) => action(),
    onSuccess: (result) => { setError(null); client.setQueryData(['zifon-status'], result) },
    onError: (err: Error) => setError(err.message),
  })
  const state = query.data
  const available = !query.isError && !!state
  return {
    state, query, error, pending: mutation.isPending, available,
    ready: !!state?.can_control && available && !mutation.isPending,
    run: (action: () => Promise<ZifonStatus>) => mutation.mutate(action),
  }
}

export function zifonAngle(value: number | null | undefined) {
  return value == null ? '—' : `${value.toFixed(1)}°`
}

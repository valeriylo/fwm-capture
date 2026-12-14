import { useCallback } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

export function useSessionRef<T>(page: string, field: string, initial: T): { current: T } {
  return useSessionState(page, field, { current: initial })[0]
}

/** Keep a panel's state across route unmounts, including late mutation results. */
export function useSessionState<T>(page: string, field: string, initial: T): [T, Dispatch<SetStateAction<T>>] {
  const client = useQueryClient()
  const key = ['panel-state', page, field]
  const { data } = useQuery({ queryKey: key, queryFn: () => initial, initialData: () => initial,
    enabled: false, staleTime: Infinity, gcTime: Infinity })
  const setValue = useCallback<Dispatch<SetStateAction<T>>>((value) => {
    client.setQueryData<T>(['panel-state', page, field], (previous) =>
      typeof value === 'function' ? (value as (old: T) => T)(previous as T) : value)
  }, [client, page, field])
  return [data as T, setValue]
}

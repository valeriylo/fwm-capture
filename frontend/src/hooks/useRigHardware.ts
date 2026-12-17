import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { SliderDevice, SliderStatus } from '../types/api'

// Coordinate units per second (≈ speed command); ≈0.000375 mm per unit, max 74800.
export const JOG_SPEEDS = [
  { id: 'fine', label: 'Точно', speed: 3000 },
  { id: 'normal', label: 'Средне', speed: 15000 },
  { id: 'fast', label: 'Быстро', speed: 50000 },
] as const
export type JogSpeedId = (typeof JOG_SPEEDS)[number]['id']

export const sliderQueryKey = ['slider-status'] as const

/**
 * Camera and slider connection, A/B points and jogging, shared by
 * «Установка → Оборудование» (pages/ConnectionPage.tsx) and the scan steps
 * «Оборудование» and «Точки A и B» (components/scan/*). Moved unchanged from
 * ConnectionPage in milestone 4.
 *
 * Jog safety: a held arrow sends a jog command every 500 ms (heartbeat); the
 * slider stops by itself when they stop arriving. Releasing the pointer,
 * leaving the window or hiding the page sends STOP, and an emergency stop
 * beacon if the page is going away.
 */
export function useRigHardware() {
  const queryClient = useQueryClient()
  const [serial, setSerial] = useState('')
  const [serialTouched, setSerialTouched] = useState(false)
  const [cameraError, setCameraError] = useState<string | null>(null)
  const [sliderError, setSliderError] = useState<string | null>(null)
  const [devices, setDevices] = useState<SliderDevice[] | null>(null)
  const activeJog = useRef(false)
  const jogHeartbeat = useRef<number | null>(null)
  const jogCommandChain = useRef<Promise<SliderStatus | undefined>>(Promise.resolve(undefined))

  const { data: cameraStatus, isLoading: cameraLoading } = useQuery({
    queryKey: ['camera-status'],
    queryFn: api.getCameraStatus,
    refetchInterval: 2000,
  })

  const { data: sliderStatus } = useQuery({
    queryKey: sliderQueryKey,
    queryFn: api.getSliderStatus,
    refetchInterval: (query) => (query.state.data?.connected ? 1000 : 5000),
  })

  useEffect(() => {
    if (cameraStatus?.connected) setCameraError(null)
  }, [cameraStatus?.connected])

  // Prefill the serial of the camera used last time (stored on the server).
  const rememberedSerial = cameraStatus?.remembered_serial ?? null
  useEffect(() => {
    if (rememberedSerial && !serialTouched) setSerial(rememberedSerial)
  }, [rememberedSerial, serialTouched])

  const connectCamera = useMutation({
    mutationFn: () => api.connectCamera(serial.trim() || undefined),
    onSuccess: () => {
      setCameraError(null)
      queryClient.invalidateQueries({ queryKey: ['camera-status'] })
    },
    onError: (err: Error) => setCameraError(err.message),
  })

  const disconnectCamera = useMutation({
    mutationFn: api.disconnectCamera,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['camera-status'] }),
    onError: (err: Error) => setCameraError(err.message),
  })

  const scanSliders = useMutation({
    mutationFn: api.scanSliders,
    onSuccess: (found) => {
      setDevices(found)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const connectSlider = useMutation({
    mutationFn: api.connectSlider,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const disconnectSlider = useMutation({
    mutationFn: api.disconnectSlider,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setDevices(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const confirmPoints = useMutation({
    mutationFn: api.confirmSliderPoints,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const setPoint = useMutation({
    mutationFn: api.setSliderPoint,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const gotoPoint = useMutation({
    mutationFn: api.gotoSliderPoint,
    onSuccess: (status) => {
      queryClient.setQueryData(sliderQueryKey, status)
      setSliderError(null)
    },
    onError: (err: Error) => setSliderError(err.message),
  })

  const clearJogHeartbeat = useCallback(() => {
    if (jogHeartbeat.current != null) {
      window.clearInterval(jogHeartbeat.current)
      jogHeartbeat.current = null
    }
  }, [])

  const [jogSpeedId, setJogSpeedId] = useState<JogSpeedId>('normal')
  const jogSpeedRef = useRef<number>(JOG_SPEEDS[1].speed)
  useEffect(() => {
    jogSpeedRef.current = JOG_SPEEDS.find((item) => item.id === jogSpeedId)?.speed ?? JOG_SPEEDS[0].speed
  }, [jogSpeedId])

  const queueJog = useCallback((direction: 'left' | 'right') => {
    const command = jogCommandChain.current
      .catch(() => undefined)
      .then(() => api.jogSlider(direction, jogSpeedRef.current))
    jogCommandChain.current = command
    void command
      .then((status) => queryClient.setQueryData(sliderQueryKey, status))
      .catch((err: Error) => {
        activeJog.current = false
        clearJogHeartbeat()
        setSliderError(err.message)
      })
  }, [clearJogHeartbeat, queryClient])

  const stopJog = useCallback((force = false) => {
    if (!activeJog.current && !force) return
    activeJog.current = false
    clearJogHeartbeat()
    const stopCommand = jogCommandChain.current
      .catch(() => undefined)
      .then(() => api.stopSlider())
    jogCommandChain.current = stopCommand
    void stopCommand
      .then((status) => queryClient.setQueryData(sliderQueryKey, status))
      .catch(async (stopError: Error) => {
        try {
          const status = await api.emergencyStopSlider()
          queryClient.setQueryData(sliderQueryKey, status)
        } catch (emergencyError) {
          const message = emergencyError instanceof Error ? emergencyError.message : stopError.message
          setSliderError(`Остановка не подтверждена: ${message}`)
        }
      })
  }, [clearJogHeartbeat, queryClient])

  const startJog = (direction: 'left' | 'right') => {
    if (activeJog.current) return
    activeJog.current = true
    setSliderError(null)
    queueJog(direction)
    jogHeartbeat.current = window.setInterval(() => {
      if (activeJog.current) queueJog(direction)
    }, 500)
  }

  useEffect(() => {
    const pointerReleaseStop = () => stopJog()
    const safetyStop = () => stopJog()
    const pageHideStop = () => {
      if (!activeJog.current) return
      stopJog()
      navigator.sendBeacon('/api/v1/slider/emergency-stop')
    }
    const visibilityStop = () => {
      if (document.visibilityState === 'hidden') pageHideStop()
    }
    window.addEventListener('pointerup', pointerReleaseStop)
    window.addEventListener('pointercancel', pointerReleaseStop)
    window.addEventListener('blur', safetyStop)
    window.addEventListener('pagehide', pageHideStop)
    document.addEventListener('visibilitychange', visibilityStop)
    return () => {
      window.removeEventListener('pointerup', pointerReleaseStop)
      window.removeEventListener('pointercancel', pointerReleaseStop)
      window.removeEventListener('blur', safetyStop)
      window.removeEventListener('pagehide', pageHideStop)
      document.removeEventListener('visibilitychange', visibilityStop)
      clearJogHeartbeat()
      if (activeJog.current) navigator.sendBeacon('/api/v1/slider/emergency-stop')
    }
  }, [clearJogHeartbeat, stopJog])

  return {
    cameraStatus, cameraLoading, serial, setSerial, setSerialTouched, rememberedSerial, cameraError,
    connectCamera, disconnectCamera,
    sliderStatus, sliderError, setSliderError, devices, scanSliders, connectSlider, disconnectSlider,
    confirmPoints, setPoint, gotoPoint, jogSpeedId, setJogSpeedId, startJog, stopJog,
  }
}

export type RigHardware = ReturnType<typeof useRigHardware>

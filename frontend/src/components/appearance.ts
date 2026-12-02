import { useSyncExternalStore } from 'react'

export type Palette = 'paper' | 'warm' | 'mist'
export type Motion = 'system' | 'reduced'
const event = 'radar-appearance'

function subscribe(callback: () => void) {
  window.addEventListener(event, callback)
  window.addEventListener('storage', callback)
  return () => {
    window.removeEventListener(event, callback)
    window.removeEventListener('storage', callback)
  }
}

const motionQuery = '(prefers-reduced-motion: reduce)'

function subscribeMotionQuery(callback: () => void) {
  if (typeof window === 'undefined' || !window.matchMedia) return () => {}
  const media = window.matchMedia(motionQuery)
  media.addEventListener('change', callback)
  return () => media.removeEventListener('change', callback)
}

function systemPrefersReducedMotion() {
  return typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia(motionQuery).matches
}

export function useAppearance() {
  const palette = useSyncExternalStore(subscribe, () => localStorage.getItem('radar.palette') || 'paper')
  const motion = useSyncExternalStore(subscribe, () => localStorage.getItem('radar.motion') || 'system')
  const systemReduced = useSyncExternalStore(subscribeMotionQuery, systemPrefersReducedMotion, () => false)
  return {
    palette, motion,
    /** True when either the OS or the in-app setting asks for less motion. */
    reducedMotion: motion === 'reduced' || systemReduced,
    setPalette(value: Palette) { localStorage.setItem('radar.palette', value); window.dispatchEvent(new Event(event)) },
    setMotion(value: Motion) { localStorage.setItem('radar.motion', value); window.dispatchEvent(new Event(event)) },
  }
}

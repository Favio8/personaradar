import { useSyncExternalStore } from 'react'

export type Palette = 'paper' | 'warm' | 'mist'
export type Motion = 'system' | 'reduced'
/** Layout of the paper feed home page: the original cards, a list + reader split, or an editorial front page. */
export type FeedLayout = 'classic' | 'clarity' | 'edition'
const event = 'radar-appearance'
const feedLayouts: readonly FeedLayout[] = ['classic', 'clarity', 'edition']

function readFeedLayout(): FeedLayout {
  const stored = localStorage.getItem('radar.feedLayout')
  return feedLayouts.includes(stored as FeedLayout) ? stored as FeedLayout : 'clarity'
}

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
  const feedLayout = useSyncExternalStore(subscribe, readFeedLayout)
  return {
    palette, motion, feedLayout,
    setFeedLayout(value: FeedLayout) { localStorage.setItem('radar.feedLayout', value); window.dispatchEvent(new Event(event)) },
    /** True when either the OS or the in-app setting asks for less motion. */
    reducedMotion: motion === 'reduced' || systemReduced,
    setPalette(value: Palette) { localStorage.setItem('radar.palette', value); window.dispatchEvent(new Event(event)) },
    setMotion(value: Motion) { localStorage.setItem('radar.motion', value); window.dispatchEvent(new Event(event)) },
  }
}

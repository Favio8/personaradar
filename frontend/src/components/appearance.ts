import { useSyncExternalStore } from 'react'

export type Palette = 'paper' | 'warm' | 'mist'
export type Motion = 'system' | 'reduced'
/** Layout of the paper feed home page: the original cards, a list + reader split, or an editorial front page. */
export type FeedLayout = 'classic' | 'clarity' | 'edition'
const event = 'radar-appearance'
const palettes: readonly Palette[] = ['paper', 'warm', 'mist']
const motions: readonly Motion[] = ['system', 'reduced']
const feedLayouts: readonly FeedLayout[] = ['classic', 'clarity', 'edition']

function readStorage(key: string): string | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage.getItem(key) : null
  } catch {
    return null
  }
}

function writeStorage(key: string, value: string): void {
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(key, value)
  } catch {
    // Ignore storage quota or restricted-mode errors.
  }
}

function readPalette(): Palette {
  const stored = readStorage('radar.palette')
  return palettes.includes(stored as Palette) ? (stored as Palette) : 'paper'
}

function readMotion(): Motion {
  const stored = readStorage('radar.motion')
  return motions.includes(stored as Motion) ? (stored as Motion) : 'system'
}

function readFeedLayout(): FeedLayout {
  const stored = readStorage('radar.feedLayout')
  return feedLayouts.includes(stored as FeedLayout) ? (stored as FeedLayout) : 'clarity'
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
  const palette = useSyncExternalStore(subscribe, readPalette, () => 'paper' as Palette)
  const motion = useSyncExternalStore(subscribe, readMotion, () => 'system' as Motion)
  const systemReduced = useSyncExternalStore(subscribeMotionQuery, systemPrefersReducedMotion, () => false)
  const feedLayout = useSyncExternalStore(subscribe, readFeedLayout, () => 'clarity' as FeedLayout)
  return {
    palette, motion, feedLayout,
    setFeedLayout(value: FeedLayout) { writeStorage('radar.feedLayout', value); window.dispatchEvent(new Event(event)) },
    /** True when either the OS or the in-app setting asks for less motion. */
    reducedMotion: motion === 'reduced' || systemReduced,
    setPalette(value: Palette) { writeStorage('radar.palette', value); window.dispatchEvent(new Event(event)) },
    setMotion(value: Motion) { writeStorage('radar.motion', value); window.dispatchEvent(new Event(event)) },
  }
}

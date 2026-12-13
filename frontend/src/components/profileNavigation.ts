export interface GuardedProfileNavigationOptions {
  inPageOnly?: boolean
}

/** Keep navigation through the profile editor explicit when a draft is dirty. */
export function guardedProfileNavigation(
  proceed: () => void,
  options: GuardedProfileNavigationOptions = {},
): void {
  const inPageOnly = options.inPageOnly ?? true
  const event = new CustomEvent('portal-before-leave', {
    cancelable: true,
    detail: { proceed, inPageOnly },
  })
  if (window.dispatchEvent(event)) proceed()
}


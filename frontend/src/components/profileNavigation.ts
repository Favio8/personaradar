/** Keep navigation through the profile editor explicit when a draft is dirty. */
export function guardedProfileNavigation(proceed: () => void): void {
  const event = new CustomEvent('portal-before-leave', { cancelable: true, detail: { proceed } })
  if (window.dispatchEvent(event)) proceed()
}


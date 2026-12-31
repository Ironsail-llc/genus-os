/**
 * Move focus to where the reader was taken, but only once they have done
 * something on this page. On a plain page load nobody left anything behind, and
 * the browser would draw a focus ring on a control nobody reached for.
 */
export function focusAfterNavigation(element: HTMLElement | null) {
  if (navigator.userActivation?.hasBeenActive === false) return;
  element?.focus({ preventScroll: true });
}

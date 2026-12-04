import "@testing-library/jest-dom/vitest"

// jsdom has no matchMedia. Tests run as if the user asked for reduced motion,
// so count-ups and brand animations show their final frame on the first
// render and no assertion races a requestAnimationFrame loop. Every other
// query (prefers-color-scheme included) answers false. A test that needs the
// animation mocks `matches: false` itself and puts this stub back afterwards
// with `restoreTestMatchMedia()`.
const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)"

export function testMatchMedia(query: string): MediaQueryList {
  return {
    matches: query === REDUCED_MOTION_QUERY,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  } as MediaQueryList
}

export function restoreTestMatchMedia(): void {
  window.matchMedia = testMatchMedia
}

restoreTestMatchMedia()

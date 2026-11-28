// Design B item 4 - shared data-moment markup.
// Every transient surface in the app (dialog, sheet, tablet modal rail, command palette)
// renders the same scrim and the same labelled shell through this factory, so focus,
// Escape, Back and scrim behaviour cannot drift between surfaces. The moment-surfaces
// check fails when a surface hand-rolls its own inline copy of the chrome.
export const MOMENT_SURFACES = [
  { kind: 'dialog', surface: '.m3-dialog', portal: true },
  { kind: 'sheet', surface: '.m3-nav-drawer.is-modal', portal: false },
  { kind: 'modal-rail', surface: '.m3-xrail.is-modal', portal: false },
  { kind: 'command', surface: '.m3-search-view', portal: false },
  { kind: 'menu', surface: '.m3-menu-select__menu', portal: true },
  { kind: 'snackbar', surface: '.m3-snackbar', portal: false },
];

// Scrim: aria-hidden, dimmed, fades in with the surface; is-leaving marks the exit clone.
export function scrimProps({ onClose, leaving = false, style } = {}) {
  return { ...(style ? { style } : {}), className: 'm3-scrim' + (leaving ? ' is-leaving' : ''), onClick: onClose, 'aria-hidden': 'true' };
}

// Shell: a labelled modal dialog - role, aria-modal and the label only, so every surface
// looks identical to a screen reader and to the Back gesture.
export function shellProps({ modal = true, labelledBy, label } = {}) {
  return {
    role: modal ? 'dialog' : undefined,
    'aria-modal': modal ? 'true' : undefined,
    ...(labelledBy ? { 'aria-labelledby': labelledBy } : label ? { 'aria-label': label } : {}),
  };
}

/**
 * Leave the current page with a real document load instead of the client router.
 *
 * The `(auth)` layout — login and setup share it — keeps its `AuthProvider` alive across client-side
 * navigations and reads `initialUser` only once, when it first mounts. A soft navigation from the
 * login form to /setup therefore arrives with the *anonymous* user the layout was rendered with: the
 * setup page sees nobody signed in and bounces the account straight back to /login. The same happens
 * the other way when a session dies under the setup form — /login would still see the old user.
 *
 * A full load re-renders the layout on the server with the session cookie as it is *now*, so the
 * provider starts from the truth. Use it only for those hand-offs; everything else stays a soft navigation.
 */
export function navigateToFreshPage(path: string): void {
  window.location.assign(path);
}

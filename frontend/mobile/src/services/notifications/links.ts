/**
 * The screens a push may open. A link inside a push is data that came over the network: it is turned into a route only
 * if it is one of these exact shapes, and never navigated to as-is. (The server builds the same links in
 * `push_service.deep_link`; tests on both sides use the same table, so they cannot drift apart unnoticed.)
 */
const ROUTES = [/^\/expense\/\d{1,10}$/, /^\/payment\/\d{1,10}$/, /^\/space\/\d{1,10}$/, /^\/space\/\d{1,10}\/settle$/];

/** `uomi://expense/12` -> `/expense/12`. Null for anything else: another scheme, a path that is not on the list, no link at all. */
export function routeFromLink(url: string | null | undefined): string | null {
  if (!url) return null;
  const match = /^uomi:\/\/([^?#]*)(?:[?#].*)?$/.exec(url.trim());
  if (!match) return null;
  const path = `/${match[1].replace(/\/+$/, '')}`;
  return ROUTES.some((route) => route.test(path)) ? path : null;
}

/**
 * A tap that arrived while nobody was signed in. The auth guard sends the app to Welcome and forgets where it was going,
 * so the route waits here and opens right after the next sign-in.
 */
let pending: string | null = null;
export const setPendingRoute = (route: string | null) => void (pending = route);
export function takePendingRoute(): string | null {
  const route = pending;
  pending = null;
  return route;
}

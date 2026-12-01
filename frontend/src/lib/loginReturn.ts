// Only resume a dashboard route on this origin after sign-in.
const dashboardRoute = /^\/(conversation|knowledge|dashboard|tracker|deliverables|goals|reviews|visions|overview|reports)\/?$/;

export function loginLink() {
  const { pathname, search, hash } = window.location;
  return dashboardRoute.test(pathname)
    ? "/login?next=" + encodeURIComponent(pathname + search + hash)
    : "/login";
}

export function afterLogin() {
  const next = new URLSearchParams(window.location.search).get("next");
  return next && dashboardRoute.test(next.split(/[?#]/, 1)[0]) ? next : "/conversation";
}

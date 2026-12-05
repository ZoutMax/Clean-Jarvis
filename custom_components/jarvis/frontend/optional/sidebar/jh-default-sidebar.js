/* Clean Jarvis step 203: one default sidebar order for the normal users (JARVIS option "Default sidebar", jh_opt_sidebar, off by
 * default; added to every page with add_extra_js_url only while the switch is on).
 * Home Assistant has no system-wide sidebar default: the order is per login, user data "sidebar" = {panelOrder, hiddenPanels}
 * (what the sidebar's own Edit saves). The default lives in ONE place, frontend SYSTEM data "jarvis-default-sidebar" (only an
 * administrator can write it, every login can read it): {version, panelOrder, hiddenPanels, admins?}. An administrator sets it with
 * JARVIS > Settings > Optional pages > Default sidebar > USE MY SIDEBAR (a copy of their own order, version + 1).
 * On load, once per login and per version, a NON-ADMIN login gets that default copied into its own "sidebar" user data, then its
 * marker "jarvis-default-sidebar-applied" = version. Later own changes stick; a new version applies once more. New users get it at
 * their first login. Administrators are skipped unless admins: true. Panels a login cannot open are simply not shown (the
 * frontend only sorts the panels that login has). Nothing names a home, a person or a page of a home.
 */
(() => {
  if (window.__jhDefaultSidebar) return;
  window.__jhDefaultSidebar = true;

  const SYSTEM_KEY = "jarvis-default-sidebar";
  const MARKER_KEY = "jarvis-default-sidebar-applied";
  const strings = (a) => Array.isArray(a) && a.every((x) => typeof x === "string");

  // decide and write with anything that has sendMessagePromise() (exported for the tests)
  async function applyDefault(conn, user) {
    const sys = (await conn.sendMessagePromise({ type: "frontend/get_system_data", key: SYSTEM_KEY })).value;
    if (!sys || !Number.isInteger(sys.version) || !strings(sys.panelOrder) || !sys.panelOrder.length) return "no-default";
    if (user && user.is_admin && sys.admins !== true) return "admin-skipped";
    const marker = (await conn.sendMessagePromise({ type: "frontend/get_user_data", key: MARKER_KEY })).value;
    if (Number.isInteger(marker) && marker >= sys.version) return "already";
    const value = { panelOrder: sys.panelOrder.slice(0, 100), hiddenPanels: strings(sys.hiddenPanels) ? sys.hiddenPanels.slice(0, 100) : [] };
    await conn.sendMessagePromise({ type: "frontend/set_user_data", key: "sidebar", value });
    await conn.sendMessagePromise({ type: "frontend/set_user_data", key: MARKER_KEY, value: sys.version });   // only after the sidebar write worked
    return "applied";
  }
  window.__jhDefaultSidebarApply = applyDefault;

  let tries = 0;
  const start = () => {
    const ha = document.querySelector("home-assistant");
    const conn = ha && ha.hass && ha.hass.connection;
    if (!conn || !(ha.hass.user && ha.hass.user.id)) {
      if (++tries < 120) setTimeout(start, 500);   // the app connects within a few seconds of load
      return;
    }
    applyDefault(conn, ha.hass.user).catch((e) => console.warn("JARVIS default sidebar", e));
  };
  start();
})();

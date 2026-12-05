/* Clean Jarvis optional "Hide HA Cloud adverts" (step 195, jh_opt_noads; off by default, admin only).
 * For homes that do not use Home Assistant Cloud (Nabu Casa): its upsell cards are hidden. Hides ONLY promo elements, nothing
 * functional; the Home Assistant Cloud settings page itself stays. Element names from home-assistant/frontend:
 *  - <cloud-discover>  the "Get the best assistant with Home Assistant Cloud" card on Settings > Voice assistants >
 *    Assistants (shown while not logged in to Home Assistant Cloud).
 *  - trial alerts/cards whose button links to /config/cloud/register (the url form's "external_get_ha_cloud" alert, the backup
 *    settings' "cloud-info" card). Only the alert or that one card around the register link, never a wider card: those hold
 *    real settings.
 * No polling, no global MutationObserver: the element classes are patched once they are defined (customElements.whenDefined),
 * so the cost is a few lines per render of those pages only. Added with add_extra_js_url while the switch is on; switching it
 * off removes the script (a page already open keeps it until it is reloaded).
 */
(() => {
  if (window.__jhHideCloudAds) return;
  window.__jhHideCloudAds = true;

  const hide = (el) => {
    if (el && el.style && el.style.display !== "none") el.style.setProperty("display", "none", "important");
  };

  // one-off deep search for instances that already exist when a class gets patched
  function sweep(tag, fn) {
    const walk = (root, depth) => {
      if (!root || depth > 40) return;
      root.querySelectorAll(tag).forEach(fn);
      root.querySelectorAll("*").forEach((n) => { if (n.shadowRoot) walk(n.shadowRoot, depth + 1); });
    };
    try { walk(document, 0); } catch (e) { /* ignore */ }
  }

  // 1) the cloud-discover promo card: hide the element itself after each (Lit) render.
  // Not connectedCallback: the browser caches lifecycle callbacks at customElements.define(), so a later prototype patch of it
  // never runs. Lit calls updated() as a normal method, before the browser paints.
  const patchDiscover = (cls) => {
    const proto = cls.prototype;
    if (proto.__jhNoAds) return;
    proto.__jhNoAds = true;
    const orig = proto.updated;
    proto.updated = function () {
      hide(this);
      if (orig) return orig.apply(this, arguments);
    };
    sweep("cloud-discover", hide);   // instances already rendered before the patch
  };

  // 2) hosts that may render a trial upsell: after each render hide the alert / card around a register link
  const REGISTER = 'a[href^="/config/cloud/register"], ha-button[href^="/config/cloud/register"]';
  const hidePromosIn = (host) => {
    const root = host.shadowRoot;
    if (!root) return;
    root.querySelectorAll(REGISTER).forEach((link) => {
      hide(link.closest("ha-alert, ha-card.cloud-info"));   // never a wider card: those hold real settings
    });
  };
  const patchHost = (cls) => {
    const proto = cls.prototype;
    if (proto.__jhNoAds) return;
    proto.__jhNoAds = true;
    const orig = proto.updated;
    proto.updated = function () {
      const r = orig ? orig.apply(this, arguments) : undefined;
      try { hidePromosIn(this); } catch (e) { /* never break the page */ }
      return r;
    };
  };

  const watch = (tag, patch) => customElements.whenDefined(tag).then(() => {
    try { patch(customElements.get(tag)); } catch (e) { console.warn("JARVIS hide-cloud-ads", tag, e); }
  });
  watch("cloud-discover", patchDiscover);
  ["ha-config-url-form", "ha-config-backup-settings"].forEach((tag) => watch(tag, (cls) => {
    patchHost(cls);
    sweep(tag, hidePromosIn);
  }));
})();

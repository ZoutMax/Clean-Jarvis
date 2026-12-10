# Multimedia login (login screen switch)

With the optional login screen on, an administrator can add a small `JARVIS | Multimedia` switch to the card's bottom row
(between the language picker and Help): JARVIS settings > Optional pages > Login screen > **Multimedia login** (on/off) and
**Multimedia address** (`https://host[:port]`, no path). The switch only appears when the login screen, the toggle and a valid
address are all set. JARVIS is always the default (the choice is not remembered) and behaves exactly as before.

With **Multimedia** selected, LOG IN (button or Enter) does not go to Home Assistant's login. The page sends the typed name and
password once, over its own https connection, to a sign-in service at the Multimedia address, then clears the password field.
The service is not part of Clean Jarvis (for example a small helper in front of Jellyfin). It must answer two paths:

## `POST <address>/jarvis-signin/check`

Request: `Content-Type: application/json`, body `{"username": "...", "password": "..."}`. The page sends no cookies
(`credentials: "omit"`), so the service must allow the Home Assistant origin with CORS (`Access-Control-Allow-Origin: <origin>`,
`Access-Control-Allow-Headers: Content-Type`, answer the `OPTIONS` preflight; add `Access-Control-Allow-Private-Network: true`
for LAN addresses).

The service should check the pair against Home Assistant's own login flow (`/auth/login_flow`, the `homeassistant` provider),
refuse accounts that need MFA, never store or log the password, and rate-limit failures (the reference helper locks an address
after 5 failures in 15 minutes).

Answers (JSON):
- `200 {"code": "<one-time code>"}`: the user is signed in on the service's side; the code is single use and lives about 60 s.
- `4xx/5xx {"error": "<text shown above the LOG IN button>"}`: for example 401 "Invalid username or password", 403 for MFA,
  429 for the lockout, 502 when the media server is down. No answer at all shows "Multimedia cannot be reached from here".

## `GET <address>/jarvis-signin/go?code=<code>`

The page opens this address (top-level navigation, so the service is on its own origin). The service trades the code (once) for
the media server's session, stores it where that web app expects it (Jellyfin: `localStorage.jellyfin_credentials`, written by
a small page on the same origin) and redirects to the app (Jellyfin: `/web/`). An unknown or used code answers `410`.
No password and no token is ever put in an address; only the one-time code is.

## Reference helper (private to one install)

JarvisSubs `signin.py` behind Caddy on `home.example.com:88` does exactly this for Jellyfin: the Home Assistant user's display name
becomes the Jellyfin user (created when missing) and gets a token through Quick Connect, like the Movies app. The address stays
LAN-only.

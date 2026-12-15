# Local Intelligence desktop runtime contract

The installed application reads its gateway bearer from
`%APPDATA%\Local Intelligence\gateway.token`. The supervisor/installer owns
creation and user-only ACLs for that file; the token is never packaged.

A development or managed launcher may instead set
`LOCAL_AI_FARM_GATEWAY_TOKEN_PATH` to an absolute token-file path. The value is
consumed only by Electron main and is never exposed through preload or renderer
state. If neither location is readable, the window still opens in its explicit
offline state and retries dynamically when the supervisor provisions the file.

External browser delegation is limited to the exact HTTPS origins enumerated in
`src/main/security.ts`; renderer content cannot request an arbitrary URL.

Build and package from this directory with `npm run dist`. The command emits a
separately named NSIS installer and portable Windows executable under `release/`.
Both include the icon and the fixed PowerShell gateway supervisor; neither
includes a bearer token or automatically starts a gateway or model.

`npm run test:e2e` runs the native Electron window against an authenticated fake
gateway on an operating-system-selected loopback port. That override is accepted
only by an unpackaged process with `LOCAL_INTELLIGENCE_E2E=1`; packaged clients
remain fixed to `127.0.0.1:8077`.

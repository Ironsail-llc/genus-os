# Connections

A person can connect their own account at another app, so that what Genus does
there for them is done as them. This page is for the admin who offers an app and
for anyone who wants to know how the sign-ins are kept.

It is not the same as a [connector](CONNECTORS.md), which gives agents a shared
service account.

## Offer an app

The app needs an MCP server that people sign in to with OAuth 2.1, and a client
registered there for Genus.

1. Choose the dashboard address people return to after they sign in, such as
   `https://genus.example.com/connections/callback`. Set it for the bridge as
   `GENUS_CONNECTIONS_REDIRECT_URL`, and register exactly that address with the
   app.
2. Register Genus as a **public** client, with no client secret. Genus proves
   itself with PKCE (S256).
3. Describe the app in a file:

    ```yaml
    id: notes
    name: Notes
    mcp_url: https://notes.example.com/mcp
    client_id: genus
    scopes: [notes.read, notes.write]
    authorization_servers: [https://login.example.com]
    # Only when the sign-in server uses another host, for its token address say:
    # other_origins: [https://tokens.example.com]
    ```

4. Offer it: `genus connector set notes.yaml --tenant acme`.

`genus connector list` shows what is offered. `genus connector remove notes`
stops everyone's use of it at once; people can still disconnect.

The file holds no secret, and one that has a field for a secret is refused. Genus
calls only the addresses in it. They must be `https`, and redirects are not
followed. If you change `mcp_url` or `client_id`, or remove the sign-in server a
person used, people sign in again: a token given for one address is never sent to
another.

The bridge and every engine read the list from the database, so they need no
shared file. They do need the same vault key (`GENUS_VAULT_KEY_FILE`).

## How a sign-in is kept

- Tokens are encrypted with the personal vault's keyring. The encryption is bound
  to the company, the person and the app, so a row copied to anyone else does not
  open.
- No page, route, log or audit row shows a token. An admin cannot read or use
  another person's connection.
- Disabling an account stops its connections at once. Enabling it again brings
  them back.
- Moving an account to another company deletes them. Moving a workload leaves
  them where they are.
- `genus vault rotate-resources` encrypts them again under a new key.

## When it stops working

There is no shared account to fall back to. Without a working connection, the
person is told to connect or sign in again.

Many apps replace the refresh token each time it is used and end the sign-in if an
old one comes back. So one process renews a connection at a time, and the others
wait for its result. If that process dies after the app answered and before the
new tokens are saved, they are lost. After 90 seconds the next use tries the stored
token once. If the app refuses it, the person is asked to sign in again.

Disconnecting deletes the tokens first, then asks the app to end them if it has a
way to.

## Routes

All are for the signed-in person in their own company. A service token, or an admin
acting in another company, gets 403.

| Route | Answer |
|---|---|
| `GET /api/connections` | `{"connections": [{connector, name, state, accountLabel, scopes, connectedAt}]}` |
| `POST /api/connections/{connector}/start` | `{authorizationUrl, expiresAt}`. Send the browser there within 10 minutes. |
| `GET /api/connections/callback` | `{"connection": {...}}`, one entry of the list |
| `DELETE /api/connections/{connector}` | `{"ok": true, "revoked": true}`. `revoked` is whether the app confirmed it. |

`state` is `connected`, `needs_sign_in`, `not_connected` or `not_offered`.

The callback answers JSON. The dashboard page at the registered address passes it
the query it was opened with (`state`, `code`, `iss`, `error`) and shows the result.
Only the person who started a sign-in can finish it, once.

A refusal is `{"detail": {"error", "message"}}`, and `message` can be shown as it is:

| Status | `error` |
|---|---|
| 400 | `sign_in_refused` |
| 403 | `account_inactive` |
| 404 | `not_connected`, `unknown_connector` |
| 503 | `not_set_up`, `temporarily_unavailable` |

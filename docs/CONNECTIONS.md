# Connections

A person can connect their own account at another app, so that what Genus does
there for them is done as them. This page is for the admin who offers an app and
for anyone who wants to know how the sign-ins are kept.

It is not the same as a [connector](CONNECTORS.md), which gives agents a shared
service account.

## Offer an app

The app needs an MCP server that people sign in to with OAuth 2.1, and a client
registered there for Genus.

1. People return to the dashboard page `/connections/callback` after they sign
   in. Set its full address, such as
   `https://genus.example.com/connections/callback`, for the bridge as
   `GENUS_CONNECTIONS_REDIRECT_URL`, and register exactly that address with the
   app.
2. Register Genus with the app and note the client id, and the client secret if
   the app gives one. Genus always uses PKCE (S256) as well.
3. Describe the app in a file:

    ```yaml
    id: notes
    name: Notes
    # One line for people to read beside it, at most 200 characters. May be left out.
    description: Your own notes. Nothing is shared without asking you.
    mcp_url: https://notes.example.com/mcp
    client_id: genus
    scopes: [notes.read, notes.write]
    authorization_servers: [https://login.example.com]
    # Only when the sign-in server uses another host, for its token address say:
    # other_origins: [https://tokens.example.com]
    # Who may use it. Leave it out for everybody.
    roles: [owner, admin, member]
    # What nobody may do in it through Genus.
    blocked_tools: [delete_*]
    # What only reads, when the app does not say so itself.
    read_tools: [search_orders]
    ```

4. Offer it: `genus connector set notes.yaml --tenant acme`.

5. If the app gave a client secret, set it. It is read from standard input, or
   from an environment variable you name, and never from the command line:

    ```sh
    genus connector secret notes --tenant acme < secret.txt
    genus connector secret notes --tenant acme --from-env NOTES_CLIENT_SECRET
    ```

`genus connector list` shows what is offered, to which roles, how many tools are
blocked and whether each app has a client secret, never the secret. `genus connector remove notes`
stops everyone's use of it at once; people can still disconnect.

The file holds no secret, and one that has a field for a secret is refused. Genus
calls only the addresses in it. They must be `https`, and redirects are not
followed. If you change `mcp_url` or `client_id`, or remove the sign-in server a
person used, people sign in again: a token given for one address is never sent to
another.

The bridge and every engine read the list from the database, so they need no
shared file. They do need the same vault key (`GENUS_VAULT_KEY_FILE`).

### Who may use an app, and what is blocked

`roles` takes `owner`, `admin`, `member`, `user` and `viewer`. Anyone else does not
see the app, and a connection they already have cannot be used; they can still
disconnect it. The role is read at every use.

`blocked_tools` takes the names of the app's tools. `*` stands for any text, and
capitals make no difference. A blocked tool is not listed and not called, also when
somebody had already been asked to approve it.

Some apps have one tool that runs many actions, and take the action's name as an
argument. Block those by that argument:

```yaml
blocked_tools:
  - tool: run_action
    argument: action
    values: [invoice_send, payment_*]
```

A call to that tool that does not give the argument as text is refused too. List
every action that must not run: one that is not listed is let through.

The values are patterns as well, so a whole family is blocked by `*_send` or
`*payment*`. Prefer that to a list: an action the app adds later is then covered.

### What runs without asking

The Assistant asks the person before every call that may change something. That is
every tool the app does not mark as read-only. Where an app leaves the mark out, or
has one tool for reading and writing, say which calls only read. `read_tools` takes
the same rules as `blocked_tools`:

```yaml
read_tools:
  - search_orders
  - tool: run_action
    argument: action
    values: [get_*, list_*]
```

What is not listed still waits for the person, and so does a call that does not give
the argument as text. Blocked wins over read. Genus takes your word for it, so list
only what cannot change anything.

These settings take effect at the next use, with no restart. Setting a file replaces the whole
description, so keep these lines in it.

### The client secret

- It is encrypted like people's tokens, bound to the company and the app, and
  rotated with them. No route, log or audit row shows it.
- Genus sends it in the header (`client_secret_basic`), or in the form when that
  is the only one of the two the sign-in server lists (`client_secret_post`).
- Setting a new secret does not make anyone sign in again.
- While it is wrong or has expired, people are told to ask their administrator.
  They keep their sign-ins, and connections work again once you set the right one.
  The log names the app.
- Changing `client_id` or `authorization_servers` forgets it, so that it never goes
  to a server it was not set for. The command says so; set it again.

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
token once. If the app refuses it, the person is asked to sign in again. An app
that gives no grace to an old refresh token always refuses it.

Disconnecting deletes the tokens first, then asks the app to end them if it has a
way to. Disconnecting and connecting again while a token is being renewed can leave
the old sign-in alive at the app; end it there.

## Routes

All are for the signed-in person in their own company. A service token, or an admin
acting in another company, gets 403.

| Route | Answer |
|---|---|
| `GET /api/connections` | `{"connections": [{connector, name, description, state, accountLabel, scopes, connectedAt}]}` |
| `POST /api/connections/{connector}/start` | `{authorizationUrl, expiresAt}`. Send the browser there within 10 minutes. |
| `GET /api/connections/callback` | `{"connection": {...}}`, one entry of the list |
| `DELETE /api/connections/{connector}` | `{"ok": true, "revoked": true}`. `revoked` is whether the app confirmed it. |

`description` is the line from the app's file, as plain text, or empty.
An app the person's role may not use is left out, or `not_offered` if they had
connected it. `state` is `connected`, `needs_sign_in`, `not_connected` or `not_offered`.

The registered address is the dashboard page `/connections/callback`. It passes the
query it was opened with (`state`, `code`, `iss`, `error`) to the callback route with
the person's session. The route answers JSON and the page shows the result. The
bridge leaves the query out of its access log; a proxy in front of the dashboard
has its own.
Only the person who started a sign-in can finish it, once.

A refusal is `{"detail": {"error", "message"}}`, and `message` can be shown as it is:

| Status | `error` |
|---|---|
| 400 | `sign_in_refused` |
| 403 | `account_inactive` |
| 404 | `not_connected`, `unknown_connector` |
| 503 | `not_set_up`, `app_setup_problem`, `temporarily_unavailable` |

A viewer can list and cannot start or disconnect.

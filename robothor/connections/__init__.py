"""A person's own sign-ins to other apps, and the tokens they give.

- ``catalog``: the apps an admin offers. Secret-free, in the database.
- ``oauth``: the requests to an app's sign-in server, and only to that.
- ``store``: the rows. Tokens are sealed to one person and one app.
- ``service``: sign in, get a usable token, disconnect. Callers use this.

There is no shared account here. A person without a working connection gets an
error that says to sign in.
"""

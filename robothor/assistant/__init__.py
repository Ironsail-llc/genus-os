"""The Assistant's private chats: one person's, read by nobody else.

- :mod:`.keys` - the session key, built by the server only.
- :mod:`.store` - chats, projects, saved prompts, preferences and search, each
  statement bound to the tenant and the person.
- :mod:`.files` - the files of chats and projects, bound the same way;
  :mod:`.reading` says what is in one.
- :mod:`.turns` - one answer: it keeps running when the person leaves and can
  be picked up again. Served by :mod:`robothor.engine.assistant_chat`.

What is said here never reaches shared memory, and the run records of a
private chat hold no words (migration 214).
"""

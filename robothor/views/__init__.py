"""Views: the one system that draws records on screen and lets a person act.

- ``spec``: what a view may contain, checked block by block.
- ``sources``: the lists a view may read, their fields and who may read them.
- ``query``: filters, sort, search and paging, turned into SQL from the field
  list only.
- ``actions``: what a person may do to a record. No agent tool reaches it.
- ``store``: views a person kept, and the draft the assistant is showing them.
- ``context``: what a chat message says about the screen, re-read here.
"""

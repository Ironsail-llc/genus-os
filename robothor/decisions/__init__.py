"""Everything waiting on a person, as one list.

A decision is a row that already exists elsewhere: a proposed action, an
agent's question, a workflow approval, or a task that waits on a person. This
package reads them as one paged list and adds what those rows lack: an owner, a
backup, a due date, reminders, and what became of the ones that expired. It
settles nothing itself; each kind is still decided by its own store.

- ``rules``: groups, labels, and which kinds may be decided together or
  proposed again.
- ``store``: :class:`~robothor.decisions.store.Decisions`, one tenant's list.
- ``reminders``: the sweep the engine runs every minute.

See ``docs/DECISIONS.md``.
"""

"""Hook workflow backlog: every event a hook workflow takes, kept in Redis and run in order.

A hook event for a workflow is written to that workflow's backlog, a Redis
stream per tenant and workflow, before the hook consumer acknowledges the
event. One drainer per workflow reads the backlog oldest first, waits for the
tool-call rate limiter exactly as long as it takes to admit the run's first
call (no polling, no backoff), starts the run with that slot reserved, and
deletes the entry once the run has finished. So:

* every event runs once, in arrival order, at the limiter's rate: a burst
  queues instead of each event retrying on its own and racing the others;
* waiting is not a failure: there is no retry budget to spend, and nothing is
  dead-lettered for being early;
* an engine that stops keeps its backlog in Redis, and the next start drains
  it from where it was. An event whose run had not started runs then; one whose
  run had started is handed to the workflow engine's resume
  (``WorkflowEngine.resume_interrupted``): the same run carries on from the
  first step that had not completed, in the event's place (a later event of
  the same workflow, or of the same key, still waits for it), and is never
  started again from the beginning. The claim is a marker set the moment the
  run starts, naming the run, so under HA a new leader cannot start a run
  another replica holds, and resumes it only once that replica is gone. A
  marker an older engine wrote names no run: that event is closed with a
  warning, as before.

A workflow whose trigger is ``concurrent`` has up to
:data:`MAX_CONCURRENT_RUNS` runs in flight, started in arrival order; any
other workflow runs its backlog one event at a time, except a workflow with a
``concurrency_key``: it runs one event per rendered key at a time and different
keys at once (up to the same ceiling); an event whose key is busy waits behind
the earlier events of that key, in arrival order, while later events of other
keys go ahead of it, as long as fewer than :data:`MAX_CONCURRENT_RUNS` keyed
entries are in memory (running or waiting behind their key); past that the
drainer reads no further until one finishes. Under HA every replica
may write to a backlog but only the leader runs it, so no event runs twice
because two replicas drained it. A non-concurrent
workflow without ``requeue_if_busy`` keeps its old contract: an event that
arrives while a run is in flight is dropped (``EventHooks``), never queued.

While an admin has a workflow paused (``robothor.engine.workflow_edits``) no run
of it starts. Entries in the backlog stay there, and every event that arrives is
kept in the database (:meth:`WorkflowBacklog.keep`), where no limit applies.
After the resume the backlog runs first, then the kept events move into it,
oldest first; until none is left, a new event is kept behind them. While the
database is away a kept event is put aside in Redis instead, so that nobody
waits for the database, and is written to it before any later one is.

An admin's edit (``robothor.engine.workflow_texts``) is used by the next run. If it
says otherwise which runs may overlap, the runs under way end first; entries that
have not started go back to the drainer, which starts them in arrival order as the
new text has it.

:meth:`WorkflowBacklog.stats` gives each workflow's depth and the age of its
oldest entry; the deferral summary line and the doctor's ``deferred_runs``
check report them (:func:`backlog_stats` reads them from another process).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import time
import uuid
from collections import deque
from typing import TYPE_CHECKING, Any

from robothor.engine import workflow_waiting
from robothor.engine.models import RunStatus
from robothor.engine.workflow_waiting import Waiting
from robothor.events.bus import MAXLEN as BUS_MAXLEN

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable

    from robothor.engine.deferrals import DeferredRuns
    from robothor.engine.workflow_edits import Mark

logger = logging.getLogger(__name__)

#: Redis key prefix; the tenant and the workflow id complete the key.
KEY_PREFIX = "robothor:workflow:backlog:"

#: The same for the stream of events put aside. It is not a backlog: what is in
#: it goes into the database before it runs.
ASIDE_PREFIX = "robothor:workflow:aside:"

#: Entries one workflow's backlog holds: no more than an event stream holds
#: (``EVENT_BUS_MAXLEN``), the budget Redis's memory is sized for. Each entry
#: is a full copy of an event, and Redis runs without eviction, so a larger
#: backlog could fill it and refuse every write on the instance. Past the cap
#: a new event is dead-lettered, loudly.
MAX_BACKLOG = BUS_MAXLEN

#: Runs of a ``concurrent`` workflow one drainer has in flight at once.
MAX_CONCURRENT_RUNS = 100

#: How long a drainer waits before trying again when something other than the
#: backlog (a cron or manual run) holds a non-concurrent workflow.
LOCK_WAIT_SECONDS = 1.0

#: Under HA, how often a drainer looks again: whether this replica now leads,
#: and for events another replica wrote (its writes wake no one here).
HA_RECHECK_SECONDS = 5.0

#: After a Redis error, how long a drainer waits before it reads again, and how
#: many times a finished entry's delete is tried.
ERROR_RETRY_SECONDS = 5.0
DELETE_ATTEMPTS = 3

#: On stop, how long runs in flight get to finish; the rest stay in the backlog.
STOP_DRAIN_SECONDS = 20

#: How long the backlog knows which events it has taken. Longer than a start
#: replays an unacknowledged one (``hooks.REPLAY_MAX_AGE_SECONDS``), so an event
#: read off its stream twice runs once.
TAKEN_SECONDS = 2 * 3600

#: How long the database gets to answer before an event is put aside.
DATABASE_SECONDS = 5.0

#: Kept events moved into the backlog at once, and how long Redis then gets to
#: have them on its disk (it syncs every second) before the database forgets them.
MOVE_EVENTS = 100
MOVE_SYNC_SECONDS = 2.0

# The source stream and event type travel with the entry.
STREAM_FIELD = "_backlog_stream"
TYPE_FIELD = "_backlog_event_type"
# When an event of a pause arrived: its entry's id only says when it was moved here.
ARRIVED_FIELD = "_backlog_arrived_at"
# Which event it is (``Waiting.source``), for one that was put aside.
SOURCE_FIELD = "_backlog_source"
# Set in memory (never written) on an entry whose run had started: the run to resume.
RESUME_FIELD = "_backlog_resume_run"

# Retry bookkeeping an older engine put on a requeued copy; not part of the event.
_INTERNAL_FIELDS = frozenset(
    {"_retry_agents", "_retry_workflows", "_rate_deferred", "_busy_requeue_count", "_retry_count"}
)


async def _wake_or_sleep(wake: asyncio.Event, seconds: float) -> None:
    """Return when ``wake`` is set or ``seconds`` have passed, whichever is first."""
    waiting = [asyncio.ensure_future(wake.wait()), asyncio.ensure_future(asyncio.sleep(seconds))]
    try:
        await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)


def _ha() -> bool:
    from robothor.engine.leader import ha_leader_enabled

    return ha_leader_enabled()


def _is_leader() -> bool:
    from robothor.engine import leader

    return leader.is_leader()


def backlog_key(tenant_id: str, workflow_id: str) -> str:
    return f"{KEY_PREFIX}{tenant_id}:{workflow_id}"


def _aside_key(tenant_id: str, workflow_id: str) -> str:
    return f"{ASIDE_PREFIX}{tenant_id}:{workflow_id}"


def _taken_key(tenant_id: str, workflow_id: str) -> str:
    """The sorted set of events a backlog has taken: source -> known until (epoch)."""
    return backlog_key(tenant_id, workflow_id) + ":taken"


def _text(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


def _texts(raw: dict[Any, Any]) -> dict[str, str]:
    return {_text(k): _text(v) for k, v in raw.items()}


def entry_age(msg_id: str, now: float) -> float:
    """Seconds since the entry was written (a stream id starts with its epoch ms)."""
    return max(now - int(msg_id.split("-", 1)[0]) / 1000, 0.0)


def workflow_event(stream: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """The event as a workflow run's context: the payload parsed when it is JSON."""
    raw = envelope.get("payload", "")
    try:
        payload: Any = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        payload = raw
    return {
        "id": envelope.get("id", ""),
        "type": envelope.get("type", ""),
        "stream": stream,
        "delivery_id": envelope.get("delivery_id", ""),
        "payload": payload,
    }


def _entry(
    workflow_id: str, stream: str, event_type: str, envelope: dict[str, Any], source: str
) -> Waiting:
    """The event as a backlog entry, with where it came from."""
    fields = {k: v for k, v in envelope.items() if k not in _INTERNAL_FIELDS}
    fields[STREAM_FIELD] = stream
    fields[TYPE_FIELD] = event_type
    return Waiting(workflow_id, source, fields, at=time.time())


def _overlap(wf: Any) -> tuple[bool, str]:
    """What the workflow's text says about which of its runs may overlap."""
    return wf.concurrent, wf.concurrency_key


def _finished(
    runs: set[asyncio.Task[None]], slots: asyncio.Semaphore, stopping: Callable[[], bool]
) -> Callable[[asyncio.Task[None]], None]:
    """The done callback of one backlog run: forget it and free its slot.

    A run cancelled by an engine stop keeps its slot: the next event must not
    start ahead of the run the stop left to resume. One cancelled while the
    engine runs (an operator stop) frees it.
    """

    def done(task: asyncio.Task[None]) -> None:
        runs.discard(task)
        if not (task.cancelled() and stopping()):
            slots.release()

    return done


class WorkflowBacklog:
    """One engine's per-workflow backlogs and their drainers."""

    def __init__(
        self,
        tenant_id: str,
        engine: Callable[[], Any],
        deferred: Callable[[], DeferredRuns | None] = lambda: None,
        leader: Callable[[], bool] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        # Whether this process may run backlogs (always, unless HA says otherwise).
        self._leader = leader or _is_leader
        self._engine = engine
        self._deferred = deferred
        self._redis: Any = None
        self._drainers: dict[str, asyncio.Task[None]] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._runs: dict[str, set[asyncio.Task[None]]] = {}
        # Entry ids this process started and has not yet removed from Redis:
        # a drainer that reads from the start again (a lost and regained
        # lead, a Redis error) skips them instead of running them twice.
        self._inflight: dict[str, set[str]] = {}
        # This engine's claims on the entries it starts: who, and since when.
        self._owner = f"{os.getpid()}:{uuid.uuid4().hex[:12]}"
        # The backlog as Redis last showed it: depth and the oldest entry id.
        # Every replica may write to a backlog that another one drains, so
        # nothing here is counted locally.
        self._seen: dict[str, tuple[int, str | None]] = {}
        # Keyed workflows: the entries waiting per rendered key, oldest first
        # (the head is running), and how many more entries the drainer may
        # take into memory: MAX_CONCURRENT_RUNS, running or waiting behind
        # their key. The rest wait in Redis.
        self._chains: dict[str, dict[str, deque[tuple[str, dict[str, str]]]]] = {}
        self._admitted: dict[str, asyncio.Semaphore] = {}
        # Workflows whose drainer reads from the oldest entry again: one it had
        # taken was handed back without having run (:meth:`_read_again`).
        self._rewind: set[str] = set()
        # Set by stop(): a keyed chain starts no further run, so an entry it
        # had not started stays in Redis, unclaimed, for the next start.
        self._stopping = False
        # Runs waiting for a paused workflow; stop() does not wait for them.
        self._parked: set[asyncio.Task[Any]] = set()
        # The resume since which none of a workflow's kept events was left: until
        # the next pause its events need no look at the database.
        self._caught_up: dict[str, Mark | None] = {}
        # Calls of the database that got no answer yet, and when it may be asked
        # again after one that failed.
        self._unanswered: set[asyncio.Future[Any]] = set()
        self._ask_again = 0.0

    def bind(self, redis_client: Any) -> None:
        self._redis = redis_client

    def key(self, workflow_id: str) -> str:
        return backlog_key(self.tenant_id, workflow_id)

    def started_key(self, workflow_id: str) -> str:
        """The hash of entries whose run has started: entry id -> who started it, and when."""
        return self.key(workflow_id) + ":started"

    async def _claim(self, workflow_id: str, msg_id: str, run_id: str = "") -> bool:
        """Mark the entry's run as started. False: another engine did, or has run
        the entry and removed it with its marker. Atomic.

        The marker may be this engine's from a try whose answer was lost; that
        one counts, or nobody would ever run the event.
        """
        started = self.started_key(workflow_id)
        token = json.dumps({"by": self._owner, "at": round(time.time(), 3), "run": run_id})
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hsetnx(started, msg_id, token)
            pipe.hget(started, msg_id)
            pipe.xrange(self.key(workflow_id), min=msg_id, max=msg_id, count=1)
            _, marker, entry = await pipe.execute()
        if self._owner not in _text(marker):
            return False
        if not entry:
            await self._redis.hdel(started, msg_id)
        return bool(entry)

    async def _close(self, workflow_id: str, msg_id: str, fields: dict[str, str], by: str) -> None:
        """Remove an entry whose run started earlier without starting it again."""
        logger.warning(
            "Workflow %s: event %s (backlog entry %s) was already started (%s) and is not "
            "started again; any step it had not finished did not run",
            workflow_id,
            fields.get("id") or "-",
            msg_id,
            by,
        )
        await self._redis.xdel(self.key(workflow_id), msg_id)
        await self._redis.hdel(self.started_key(workflow_id), msg_id)

    def stats(self, workflow_id: str) -> tuple[int, float]:
        """The workflow's backlog depth and the age (seconds) of its oldest entry.

        As Redis showed it at this process's last write, run or look: cheap
        and synchronous, for the summary line.
        """
        depth, oldest = self._seen.get(workflow_id, (0, None))
        if not depth or oldest is None:
            return 0, 0.0
        return depth, entry_age(oldest, time.time())

    async def _refresh(self, workflow_id: str) -> int:
        """Read the backlog's depth and oldest entry from Redis into :meth:`stats`."""
        key = self.key(workflow_id)
        depth = int(await self._redis.xlen(key) or 0)
        head = await self._redis.xrange(key, min="-", max="+", count=1) if depth else []
        self._seen[workflow_id] = (depth, _text(head[0][0]) if head else None)
        return depth

    async def _taken(self, workflow_id: str, source: str) -> bool:
        """Whether the backlog has had this event, read off its stream before."""
        key = _taken_key(self.tenant_id, workflow_id)
        return bool(source) and await self._redis.zscore(key, source) is not None

    async def enqueue(
        self,
        redis_client: Any,
        wf: Any,
        stream: str,
        event_type: str,
        envelope: dict[str, Any],
        source: str = "",
    ) -> bool:
        """Write the event to the workflow's backlog. False when the backlog is full.

        ``source`` names the event, the stream and the entry it was read as; one
        the backlog has had is not written again. Raises when Redis refuses the
        write: the caller must then not acknowledge the event as handled by the
        backlog.
        """
        if self._redis is None:
            self._redis = redis_client
        if await self._taken(wf.id, source):
            return True
        depth = int(await self._redis.xlen(self.key(wf.id)) or 0)
        if depth >= MAX_BACKLOG:
            return False
        event = _entry(wf.id, stream, event_type, envelope, source)
        # Deferred by the rate limit: the limit's free slots are already
        # spoken for by the events waiting ahead of this one. Counted once,
        # here; however long it then waits, it is one deferred run.
        ahead = depth - len(self._inflight.get(wf.id, ()))
        free = self._engine().first_step_free_slots(wf)
        deferred = self._deferred() if free is not None and ahead >= free else None
        taken = _taken_key(self.tenant_id, wf.id)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.xadd(self.key(wf.id), event.fields)
            if source:
                pipe.zadd(taken, {source: event.at + TAKEN_SECONDS})
                pipe.zremrangebyscore(taken, "-inf", event.at)
            await pipe.execute()
        # Written: from here on nothing may raise, or the caller would run it twice.
        self._start(wf.id)
        with contextlib.suppress(Exception):
            await self._refresh(wf.id)
        if deferred is not None:
            await deferred.record(wf.id, self._redis)  # logs, never raises
        return True

    async def keep(
        self,
        redis_client: Any,
        wf: Any,
        stream: str,
        event_type: str,
        envelope: dict[str, Any],
        source: str = "",
    ) -> bool:
        """Keep the event if the workflow is paused, or if events of a pause are
        still there for it to run behind. False: it goes the usual way.

        It is kept in the database, or put aside in Redis while that is away.
        Returns once the event is safe in one of them: the caller acknowledges
        it only then.
        """
        if self._redis is None:
            self._redis = redis_client
        edits = self._engine().edits
        event = _entry(wf.id, stream, event_type, envelope, source or uuid.uuid4().hex)
        while True:
            state = await edits.refresh(wf.id)
            if state.paused is None and state.resumed == self._caught_up.get(wf.id):
                return False  # never paused, or nothing is left of it
            await edits.note_events(wf.id)
            try:
                await self._write_down(wf.id)
                if state.paused is None and not await self._kept(wf.id, 1):
                    # Not noted while another replica may be keeping one, or a
                    # write that was given up may still get through.
                    if not _ha() and not self._unanswered:
                        self._caught_up[wf.id] = state.resumed
                    return False
                if not await self._taken(wf.id, source):
                    await self._database(workflow_waiting.keep, [event])
            except Exception as e:
                logger.warning(
                    "Workflow %s: the database did not take an event that has to wait: %r",
                    wf.id,
                    e,
                )
                try:
                    await self._put_aside(event)
                except Exception as error:
                    logger.error(
                        "Workflow %s: an event has to wait and could not be kept, "
                        "retrying in %ds: %r",
                        wf.id,
                        int(ERROR_RETRY_SECONDS),
                        error,
                    )
                    await asyncio.sleep(ERROR_RETRY_SECONDS)
                    continue
            self._caught_up.pop(wf.id, None)
            self._start(wf.id)
            return True

    async def _database(self, call: Callable[..., Any], *args: Any) -> Any:
        """A call of ``workflow_waiting``, given up when it gets no answer.

        After one that failed the database is left alone for a moment: every
        event of the engine waits behind the one that asks.
        """
        if time.monotonic() < self._ask_again:
            raise ConnectionError("the database did not answer a moment ago")
        asked = asyncio.ensure_future(asyncio.to_thread(call, self.tenant_id, *args))
        self._unanswered.add(asked)
        asked.add_done_callback(self._unanswered.discard)
        try:
            async with asyncio.timeout(DATABASE_SECONDS):
                return await asyncio.shield(asked)  # its thread goes on in any case
        except Exception:
            self._ask_again = time.monotonic() + ERROR_RETRY_SECONDS
            raise

    async def _kept(self, workflow_id: str, limit: int) -> list[Waiting]:
        """The oldest events of a pause that are still in the database."""
        found: list[Waiting] = await self._database(workflow_waiting.oldest, workflow_id, limit)
        return found

    async def _put_aside(self, event: Waiting) -> None:
        key = _aside_key(self.tenant_id, event.workflow_id)
        if int(await self._redis.xlen(key) or 0) >= MAX_BACKLOG:
            raise OverflowError("as many events are put aside as Redis has room for")
        own = {SOURCE_FIELD: event.source, ARRIVED_FIELD: str(event.at)}
        await self._redis.xadd(key, {**event.fields, **own})

    async def _write_down(self, workflow_id: str) -> None:
        """Move what was put aside into the database, oldest first.

        An event leaves Redis once the database has it. Should it get there
        twice (two replicas, or an answer that was lost), its ``source`` makes
        it one row, and one that has run meanwhile is found taken.
        """
        key = _aside_key(self.tenant_id, workflow_id)
        while entries := await self._redis.xrange(key, count=MOVE_EVENTS):
            events = []
            for _, raw in entries:
                fields = _texts(raw)
                source, at = fields.pop(SOURCE_FIELD), float(fields.pop(ARRIVED_FIELD))
                events.append(Waiting(workflow_id, source, fields, at))
            await self._database(workflow_waiting.keep, events)
            await self._redis.xdel(key, *(msg_id for msg_id, _ in entries))

    async def _move_kept(self, workflow_id: str) -> bool:
        """Move the oldest kept events to the backlog, which has been read to its end.

        False: none is left. An event leaves the database only once Redis has had
        time to write it down and still has it. If this process stops before
        that, or another replica took over, the event is found taken and is not
        moved twice.
        """
        await self._write_down(workflow_id)
        events = await self._kept(workflow_id, MOVE_EVENTS)
        if not events:
            return False
        taken, sources = _taken_key(self.tenant_id, workflow_id), [e.source for e in events]
        async with self._redis.pipeline(transaction=True) as pipe:
            await pipe.watch(taken)  # changed by someone else meanwhile: execute() raises
            known = await pipe.zmscore(taken, sources)
            new = [e for e, until in zip(events, known, strict=True) if until is None]
            pipe.multi()
            for event in new:
                pipe.xadd(self.key(workflow_id), {**event.fields, ARRIVED_FIELD: str(event.at)})
                pipe.zadd(taken, {event.source: math.inf})
            await pipe.execute()
        if new:
            await asyncio.sleep(MOVE_SYNC_SECONDS)
            if None in await self._redis.zmscore(taken, sources):
                return True  # Redis went down and lost them: they are moved again
        await self._database(workflow_waiting.remove, [e.id for e in events])
        await self._redis.zadd(taken, dict.fromkeys(sources, time.time() + TAKEN_SECONDS))
        return True

    async def resume(self, redis_client: Any, workflow_ids: list[str]) -> None:
        """Pick up what a previous engine left in the backlogs of ``workflow_ids``."""
        self._redis = redis_client
        edits = self._engine().edits
        for workflow_id in workflow_ids:
            if edits.ever_paused(workflow_id):
                self._start(workflow_id)  # events of a pause may be in the database
        for workflow_id in workflow_ids:
            depth = await self._refresh(workflow_id)
            if depth:
                _, oldest = self.stats(workflow_id)
                logger.info(
                    "Resuming workflow backlog: workflow=%s backlog=%d oldest=%ds",
                    workflow_id,
                    depth,
                    int(oldest),
                )
            # Under HA the leader may be another replica's writes away.
            if depth or _ha():
                self._start(workflow_id)
        await self._name_the_gone()

    async def _name_the_gone(self) -> None:
        """Warn of a workflow that an update removed or renamed while events wait for it."""
        engine = self._engine()
        gone = [i for i in engine.edits.once_paused() if engine.get_workflow(i) is None]
        if not gone:
            return
        try:
            kept = await self._database(workflow_waiting.counts)
            for workflow_id in gone:
                waiting, _ = kept.get(workflow_id, (0, 0.0))
                for key in (self.key(workflow_id), _aside_key(self.tenant_id, workflow_id)):
                    waiting += int(await self._redis.xlen(key) or 0)
                if waiting:
                    logger.warning(
                        "Workflow %s was paused and is no longer there; %d events wait for it "
                        "and run once a workflow with that id is loaded and resumed",
                        workflow_id,
                        waiting,
                    )
        except Exception as e:
            logger.warning("Not known whether events wait for %s: %r", ", ".join(gone), e)

    async def stop(self, timeout: float = STOP_DRAIN_SECONDS) -> None:
        """Stop starting runs; give those in flight ``timeout`` seconds, then cancel them.

        Whatever has not finished stays in Redis for the next start.
        """
        self._stopping = True
        drainers = list(self._drainers.values())
        for task in drainers:
            task.cancel()
        for task in drainers:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        runs = [t for group in self._runs.values() for t in group]
        for task in self._parked:
            task.cancel()  # its event has not started, and a pause can last for days
        if runs:
            await asyncio.wait(runs, timeout=timeout)
        for task in runs:
            task.cancel()
        await asyncio.gather(*runs, return_exceptions=True)
        self._drainers.clear()
        self._runs.clear()
        self._wake.clear()
        self._inflight.clear()
        self._seen.clear()
        self._chains.clear()
        self._admitted.clear()
        self._rewind.clear()
        self._caught_up.clear()
        self._stopping = False

    def _engine_stopping(self) -> bool:
        """Whether this backlog or its workflow engine is stopping."""
        return self._stopping or getattr(self._engine(), "stopped", False) is True

    def _start(self, workflow_id: str) -> None:
        wake = self._wake.setdefault(workflow_id, asyncio.Event())
        wake.set()
        task = self._drainers.get(workflow_id)
        if task is None or task.done():
            self._drainers[workflow_id] = asyncio.create_task(
                self._drain(workflow_id), name=f"workflow-backlog:{workflow_id}"
            )

    def _read_again(self, workflow_id: str) -> None:
        """Have the drainer read from the oldest entry again."""
        self._rewind.add(workflow_id)
        wake = self._wake.get(workflow_id)
        if wake is not None:
            wake.set()

    def _in_force(self, wf: Any) -> Any:
        """The workflow as an edit has it by now."""
        return self._engine().get_workflow(wf.id) or wf

    async def _drain(self, workflow_id: str) -> None:
        """Start the backlog's runs oldest first, each once the limiter admits it.

        A Redis error is logged and retried after a pause, the read position
        kept: the drain carries on by itself, without waiting for a new event.
        """
        wake = self._wake[workflow_id]
        runs = self._runs.setdefault(workflow_id, set())
        inflight = self._inflight.setdefault(workflow_id, set())
        key = self.key(workflow_id)
        cursor = "-"
        overlap: tuple[bool, str] | None = None
        slots = asyncio.Semaphore(1)
        ha = _ha()
        breaker_stopped = False
        while True:
            if ha and not self._leader():
                # Another replica leads and runs this backlog. Start over from
                # the oldest entry once this one leads: the other has deleted
                # what it finished, and what this one started is skipped.
                cursor = "-"
                await asyncio.sleep(HA_RECHECK_SECONDS)
                continue
            wake.clear()
            if workflow_id in self._rewind:
                self._rewind.discard(workflow_id)
                cursor = "-"
            try:
                entries = await self._redis.xrange(key, min=cursor, max="+", count=1)
            except Exception as e:
                logger.warning(
                    "Workflow %s backlog unreadable, retrying in %ds: %s",
                    workflow_id,
                    int(ERROR_RETRY_SECONDS),
                    e,
                )
                await asyncio.sleep(ERROR_RETRY_SECONDS)
                continue
            if not entries:
                try:
                    edits = self._engine().edits
                    state = await edits.refresh(workflow_id)
                    if state.paused is not None:
                        await edits.wait_while_paused(workflow_id)
                        continue  # days may have passed: look again at everything
                    left = state.resumed != self._caught_up.get(workflow_id)
                    if left and await self._move_kept(workflow_id):
                        continue
                except Exception as e:
                    logger.warning(
                        "Workflow %s: the events of its pause could not be moved, "
                        "retrying in %ds: %s",
                        workflow_id,
                        int(ERROR_RETRY_SECONDS),
                        e,
                    )
                    await asyncio.sleep(ERROR_RETRY_SECONDS)
                    continue
                if ha:
                    await _wake_or_sleep(wake, HA_RECHECK_SECONDS)
                else:
                    await wake.wait()
                continue
            raw_id, raw = entries[0]
            msg_id = _text(raw_id)
            before, cursor = cursor, "(" + msg_id
            if msg_id in inflight:
                continue  # started here already, still running or not yet removed
            fields = _texts(raw)
            try:
                started = await self._redis.hget(self.started_key(workflow_id), msg_id)
                if started is not None:
                    # Its run started before (a stop or crash cut it off, or the
                    # replica that led then still runs it): never start it
                    # again; resume it, in its place.
                    run_id = _started_run(_text(started))
                    if not run_id:
                        await self._close(workflow_id, msg_id, fields, _text(started))
                        continue
                    fields[RESUME_FIELD] = run_id
            except Exception as e:
                logger.warning(
                    "Workflow %s backlog unreadable, retrying in %ds: %s",
                    workflow_id,
                    int(ERROR_RETRY_SECONDS),
                    e,
                )
                cursor = before  # read this entry again
                await asyncio.sleep(ERROR_RETRY_SECONDS)
                continue
            wf = self._engine().get_workflow(workflow_id)
            if wf is None:
                logger.warning(
                    "Workflow %s is no longer loaded: its backlog waits in Redis", workflow_id
                )
                return
            if _overlap(wf) != overlap:
                while runs:  # started by an earlier drainer, or before an edit
                    await asyncio.wait(set(runs))
                overlap, cursor = _overlap(wf), "-"
                slots = asyncio.Semaphore(MAX_CONCURRENT_RUNS if wf.concurrent else 1)
                continue
            if wf.concurrency_key:
                admitted = self._admitted.get(workflow_id)
                if admitted is None:
                    admitted = self._admitted[workflow_id] = asyncio.Semaphore(MAX_CONCURRENT_RUNS)
                await admitted.acquire()
                if workflow_id in self._rewind or _overlap(self._in_force(wf)) != overlap:
                    # A key's chain ended while this entry waited: its entries
                    # come first, so read again from the oldest.
                    admitted.release()
                    cursor = "-"
                    continue
                inflight.add(msg_id)
                self._queue_by_key(wf, msg_id, fields)
                continue
            await slots.acquire()
            from robothor.engine.fleet_breakers import (
                check_workflow_breaker,
                release_breaker_probe,
            )

            if RESUME_FIELD in fields:
                # A run already admitted once: no breaker, no first-call slot.
                inflight.add(msg_id)
                task = asyncio.create_task(
                    self._run(wf, msg_id, fields, None), name=f"workflow-backlog-run:{workflow_id}"
                )
                runs.add(task)
                task.add_done_callback(_finished(runs, slots, self._engine_stopping))
                continue
            if check_workflow_breaker(
                f"workflow:{workflow_id}",
                tenant_id=self.tenant_id,
                record_stop=not breaker_stopped,
            ):
                breaker_stopped = True
                slots.release()
                cursor = before
                await _wake_or_sleep(wake, ERROR_RETRY_SECONDS)
                continue
            breaker_stopped = False
            try:
                wf, stamp = await self._admit(wf)
            except BaseException:
                release_breaker_probe(f"workflow:{workflow_id}")
                slots.release()
                raise
            if workflow_id in self._rewind or _overlap(wf) != overlap:
                # An edit came while this entry waited; an earlier one may have
                # been handed back.
                self._engine().release_first_step(wf, stamp)
                release_breaker_probe(f"workflow:{workflow_id}")
                slots.release()
                cursor = "-"
                continue
            inflight.add(msg_id)
            task = asyncio.create_task(
                self._run(wf, msg_id, fields, stamp), name=f"workflow-backlog-run:{workflow_id}"
            )
            runs.add(task)
            task.add_done_callback(_finished(runs, slots, self._engine_stopping))

    def _queue_by_key(self, wf: Any, msg_id: str, fields: dict[str, str]) -> None:
        """Queue an entry of a keyed workflow behind the earlier entries of its key."""
        from robothor.engine.workflow import render_concurrency_key

        event = workflow_event(fields.get(STREAM_FIELD, ""), fields)
        key = render_concurrency_key(wf.concurrency_key, {"steps": {}, "event": event})
        # No key: the run fails as soon as it starts (WorkflowEngine.execute);
        # it waits behind nothing and holds nothing up.
        chain_key = key if key is not None else f"\0{msg_id}"
        chains = self._chains.setdefault(wf.id, {})
        queue = chains.get(chain_key)
        if queue is not None:
            queue.append((msg_id, fields))
            return
        queue = deque([(msg_id, fields)])
        chains[chain_key] = queue
        runs = self._runs.setdefault(wf.id, set())
        task = asyncio.create_task(
            self._run_key(wf, chain_key, queue), name=f"workflow-backlog-key:{wf.id}"
        )
        runs.add(task)
        task.add_done_callback(runs.discard)

    async def _run_key(self, wf: Any, key: str, queue: deque[tuple[str, dict[str, str]]]) -> None:
        """Run one key's entries in arrival order; each frees its place in memory when done.

        An entry leaves the queue only once its run has finished. Should a run
        raise, or an edit change the key, the chain ends: the entries it had not
        finished are handed back to the drainer, which reads them from Redis again
        (one whose run had started is closed, never run twice).
        """
        from robothor.engine.fleet_breakers import check_workflow_breaker, release_breaker_probe

        admitted = self._admitted[wf.id]
        scope = f"workflow:{wf.id}"
        overlap = _overlap(wf)
        try:
            while queue and not self._stopping and _overlap(wf) == overlap:
                msg_id, fields = queue[0]
                if RESUME_FIELD in fields:
                    await self._run(wf, msg_id, fields, None)
                    queue.popleft()
                    admitted.release()
                    wf = self._in_force(wf)
                    continue
                stopped = False
                while check_workflow_breaker(
                    scope, tenant_id=self.tenant_id, record_stop=not stopped
                ):
                    stopped = True
                    await asyncio.sleep(ERROR_RETRY_SECONDS)
                try:
                    wf, stamp = await self._admit(wf)
                except BaseException:
                    release_breaker_probe(scope)
                    raise
                if _overlap(wf) != overlap:
                    self._engine().release_first_step(wf, stamp)
                    release_breaker_probe(scope)
                    break
                await self._run(wf, msg_id, fields, stamp)
                queue.popleft()
                admitted.release()
                wf = self._in_force(wf)
        except Exception as e:
            logger.error(
                "Workflow %s backlog run failed; its key's entries are read again: %s",
                wf.id,
                e,
                exc_info=True,
            )
            await asyncio.sleep(ERROR_RETRY_SECONDS)
        finally:
            # Nothing awaits between the last popleft and here, so the drainer
            # cannot have queued behind a chain that is ending.
            chains = self._chains.get(wf.id, {})
            if chains.get(key) is queue:
                del chains[key]
            inflight = self._inflight.get(wf.id, set())
            for msg_id, _ in queue:
                inflight.discard(msg_id)
                admitted.release()
            if queue and not self._stopping:
                self._read_again(wf.id)

    async def _admit(self, wf: Any) -> tuple[Any, float | None]:
        """Wait until the workflow is not paused and the limiter admits the run's
        first call. Returns the definition in force by then, and the slot reserved."""
        engine = self._engine()
        while True:
            await self._wait_while_paused(wf.id)
            wf = self._in_force(wf)
            wait = engine.first_step_rate_wait(wf)
            if wait <= 0:
                return wf, engine.reserve_first_step(wf)
            await asyncio.sleep(wait)

    async def _wait_while_paused(self, workflow_id: str) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._parked.add(task)
        try:
            await self._engine().edits.wait_while_paused(workflow_id)
        finally:
            self._parked.discard(task)

    async def run_now(
        self,
        wf: Any,
        stream: str,
        event_type: str,
        envelope: dict[str, Any],
        source: str = "",
    ) -> None:
        """Run one event outside the backlog (Redis refused the write). Not ordered,
        and kept only if the workflow is paused before its run starts."""
        from robothor.engine.fleet_breakers import check_workflow_breaker

        if check_workflow_breaker(f"workflow:{wf.id}", tenant_id=self.tenant_id):
            return
        await self._execute(wf, stream, event_type, dict(envelope), None, source=source)

    async def _run(self, wf: Any, msg_id: str, fields: dict[str, str], stamp: float | None) -> None:
        resume = fields.pop(RESUME_FIELD, "")
        stream = fields.pop(STREAM_FIELD, "")
        event_type = fields.pop(TYPE_FIELD, fields.get("type", ""))
        if resume:
            done = await self._resume(wf, msg_id, fields, resume)
        else:
            done = await self._execute(wf, stream, event_type, fields, stamp, msg_id=msg_id)
        if not done:
            # Another replica started the run, or an edit changed its overlap.
            self._inflight.get(wf.id, set()).discard(msg_id)
            return
        for attempt in range(DELETE_ATTEMPTS):
            try:
                await self._redis.xdel(self.key(wf.id), msg_id)
            except Exception as e:
                if attempt + 1 == DELETE_ATTEMPTS:
                    # Kept in _inflight, so this process never runs it again;
                    # a restart before Redis is back would.
                    logger.error(
                        "Could not remove a finished entry from %s's backlog: %s", wf.id, e
                    )
                    return
                await asyncio.sleep(ERROR_RETRY_SECONDS)
            else:
                break
        # The entry first, then its started marker: a marker left without an
        # entry is harmless; an entry left without its marker would run again.
        with contextlib.suppress(Exception):
            await self._redis.hdel(self.started_key(wf.id), msg_id)
        self._inflight.get(wf.id, set()).discard(msg_id)
        with contextlib.suppress(Exception):
            await self._refresh(wf.id)

    async def _resume(self, wf: Any, msg_id: str, fields: dict[str, str], run_id: str) -> bool:
        """Resume the entry's interrupted run and wait for it. False: another engine removed it.

        True means the entry is done with (the run resumed and ended, or had
        already ended), and is removed. A run nobody can resume (an older
        engine's) is closed with a warning, as before.
        """
        engine = self._engine()
        while True:
            outcome = await engine.resume_interrupted(run_id)
            if outcome.outcome not in ("error", "live"):
                break
            # The database could not be asked, or the run's owner still looks
            # alive (it runs it, or under HA it died inside the owner grace):
            # the event keeps its place and waits, and so do later events of
            # its workflow or key, unless the owner has removed the entry.
            await asyncio.sleep(ERROR_RETRY_SECONDS)
            with contextlib.suppress(Exception):
                if not await self._redis.xrange(self.key(wf.id), min=msg_id, max=msg_id):
                    return False
        if outcome.outcome == "unknown":
            await self._close(wf.id, msg_id, fields, f"run {run_id}, not resumable")
        return True

    async def _execute(
        self,
        wf: Any,
        stream: str,
        event_type: str,
        fields: dict[str, Any],
        stamp: float | None,
        *,
        msg_id: str | None = None,
        source: str = "",
    ) -> bool:
        """Run the workflow for one event; raises only when cancelled.

        With ``msg_id`` (a backlog entry) the run claims the entry the moment it
        starts. False: another engine had already started this event's run, or an
        edit changed which runs may overlap and the entry was handed back.
        """
        engine = self._engine()
        overlap = _overlap(wf)
        claim: dict[str, bool] = {}
        # Named up front so the claim can name it: a stop or crash mid-run
        # then leaves the run to resume (_resume), not to close.
        run_id = str(uuid.uuid4())

        async def on_start() -> bool:
            if _overlap(self._in_force(wf)) != overlap:
                claim["error"] = True  # not started: the loop above hands the entry back
                return False
            try:
                claim["won"] = await self._claim(wf.id, msg_id or "", run_id)
            except Exception as e:
                # Unclaimed is unstarted: try again shortly rather than run unclaimed.
                logger.warning("Workflow %s: could not claim a backlog entry: %s", wf.id, e)
                claim["error"] = True
                return False
            return claim["won"]

        from robothor.engine.fleet_breakers import record_workflow_outcome, release_breaker_probe

        try:
            while True:
                if msg_id is not None and _overlap(self._in_force(wf)) != overlap:
                    engine.release_first_step(wf, stamp)
                    release_breaker_probe(f"workflow:{wf.id}")
                    self._read_again(wf.id)
                    return False
                claim.clear()
                run = await engine.execute(
                    workflow_id=wf.id,
                    trigger_type="hook",
                    trigger_detail=f"{stream}:{event_type}",
                    initial_context={"event": workflow_event(stream, fields)},
                    user_id=f"service:workflow:{wf.id}",
                    user_role="service",
                    rate_slot=stamp,
                    on_start=on_start if msg_id is not None else None,
                    run_id=run_id if msg_id is not None else None,
                )
                if claim.get("won") is False and not claim.get("error"):
                    engine.release_first_step(wf, stamp)
                    release_breaker_probe(f"workflow:{wf.id}")
                    return False
                if run.status != RunStatus.SKIPPED or getattr(run, "rate_limited", False):
                    record_workflow_outcome(f"workflow:{wf.id}", run=run)
                    break
                # A cron or manual run holds the workflow, or it was paused just
                # now: this event waits its turn instead of being dropped, and
                # gives its slot back meanwhile.
                engine.release_first_step(wf, stamp)
                if msg_id is None and await self.keep(
                    self._redis, wf, stream, event_type, fields, source
                ):
                    release_breaker_probe(f"workflow:{wf.id}")
                    return True
                await asyncio.sleep(LOCK_WAIT_SECONDS)
                wf, stamp = await self._admit(wf)
        except asyncio.CancelledError:
            release_breaker_probe(f"workflow:{wf.id}")
            raise  # the engine is stopping: the entry stays for the next start
        except Exception as e:
            record_workflow_outcome(f"workflow:{wf.id}", error=str(e))
            logger.error(
                "Workflow %s failed (hook %s:%s): %s", wf.id, stream, event_type, e, exc_info=True
            )
        return True


def _started_run(marker: str) -> str:
    """The run a started marker names; "" for an older engine's marker."""
    try:
        data = json.loads(marker)
    except (TypeError, ValueError):
        return ""
    return str(data.get("run") or "") if isinstance(data, dict) else ""


def backlog_stats(
    client: Any, tenant_id: str, *, now: float | None = None
) -> dict[str, tuple[int, float]]:
    """Every non-empty backlog of one tenant: workflow id -> (depth, oldest age). Reads only.

    ``client`` is a synchronous Redis client.
    """
    at = time.time() if now is None else now
    prefix = f"{KEY_PREFIX}{tenant_id}:"
    out: dict[str, tuple[int, float]] = {}
    # Streams only: each backlog's started-marker hash lives under the same prefix.
    for raw_key in client.scan_iter(match=prefix + "*", _type="stream"):
        key = _text(raw_key)
        depth = int(client.xlen(key) or 0)
        if not depth:
            continue
        head = client.xrange(key, min="-", max="+", count=1)
        age = entry_age(_text(head[0][0]), at) if head else 0.0
        out[key[len(prefix) :]] = (depth, age)
    return out


def waiting_events(
    client: Any, tenant_id: str, workflow_ids: list[str]
) -> dict[str, tuple[int, float]]:
    """The events that have arrived and started no run yet: workflow id -> (how
    many, when the oldest arrived). A workflow without any is left out.

    ``client`` is a synchronous Redis client. Reads the database too.
    """
    kept = workflow_waiting.counts(tenant_id)
    out: dict[str, tuple[int, float]] = {}
    for workflow_id in workflow_ids:
        count, since = kept.get(workflow_id, (0, math.inf))
        aside = _aside_key(tenant_id, workflow_id)
        for _, raw in client.xrange(aside, count=1):
            count += int(client.xlen(aside))
            since = min(since, float(_texts(raw)[ARRIVED_FIELD]))
        key = backlog_key(tenant_id, workflow_id)
        depth = int(client.xlen(key) or 0)
        if depth:
            started = {_text(i) for i in client.hkeys(key + ":started")}
            running = sum(1 for i in started if client.xrange(key, min=i, max=i, count=1))
            if count:
                # In the backlog and not yet out of the database: one event.
                moving = workflow_waiting.oldest(tenant_id, workflow_id, MOVE_EVENTS)
                if moving:
                    taken = client.zmscore(
                        _taken_key(tenant_id, workflow_id), [e.source for e in moving]
                    )
                    count -= sum(1 for known in taken if known is not None)
            count += depth - running
            for raw_id, raw in client.xrange(key, min="-", max="+", count=running + 1):
                if _text(raw_id) not in started:
                    fields = _texts(raw)
                    written = int(_text(raw_id).split("-", 1)[0]) / 1000
                    since = min(since, float(fields.get(ARRIVED_FIELD, written)))
                    break
        if count > 0:
            out[workflow_id] = (count, since)
    return out

"""The last model of a private chat refuses for a moment: the person waits with it."""

from __future__ import annotations

import asyncio
import time

_sleep = asyncio.sleep
_now = time.monotonic

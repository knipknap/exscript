#
# Copyright (C) 2010-2017 Samuel Abels
# The MIT License (MIT)
#
# Permission is hereby granted, free of charge, to any person obtaining
# a copy of this software and associated documentation files
# (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
# IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
# CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
# TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
# SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""
A buffer object.
"""

import functools
import re
import threading
from collections.abc import Callable, Iterable
from typing import IO, Any

from .cast import to_regexs

# Monitors search only the tail of the buffer, but still see this many
# characters before it, e.g. for \b or a lookbehind.
_CONTEXT = 256
# Appends shorter than _SMALL characters, e.g. of an echo that arrives
# character by character, are joined in steps: every _MERGE strings of the
# same step into one of the next step, and all of them once they add up to
# _SMALL characters. So the buffer holds few strings, and each character is
# copied only a few times.
_SMALL = 1024
_MERGE = 4


def _locked[R](method: Callable[..., R]) -> Callable[..., R]:
    """
    Wraps the given method of MonitoredBuffer such that it holds the lock
    of the buffer while it runs.
    """

    @functools.wraps(method)
    def wrapper(self: 'MonitoredBuffer', *args: Any, **kwargs: Any) -> R:
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class MonitoredBuffer:
    """
    A specialized string buffer that allows for monitoring
    the content using regular expression-triggered callbacks.
    The methods are thread-safe: the NETCONF adapter, for example, appends
    in ncclient's thread while the caller searches.
    """

    def __init__(self, io: IO[str] | None = None) -> None:
        """
        Constructor.

        :type  io: file-like object|None
        :param io: A writable and seekable text file, such as a StringIO,
            whose content the buffer keeps equal to its own: append() writes
            to it, pop() rewrites it, and clear() truncates it. The buffer
            never reads from it. Without one, the io attribute is None.
        """
        self.io = io
        # Each monitor is a mutable list: the regular expressions, the
        # callback, the end of the last match, and the limit.
        self.monitors: list[list[Any]] = []
        # The content is the concatenation of the chunks, so appending copies
        # nothing. The last len(_steps) chunks, _run_size characters in all,
        # come from short appends, and _steps has the step of each; see _SMALL.
        self._chunks: list[str] = []
        self._steps: list[int] = []
        self._size = 0
        self._run_size = 0
        self._lock = threading.RLock()
        self.clear()

    def _joined(self) -> str:
        """
        Joins the chunks into one, which replaces them, and returns it.
        """
        if len(self._chunks) > 1:
            self._chunks = [''.join(self._chunks)]
            self._steps.clear()
            self._run_size = 0
        return self._chunks[0] if self._chunks else ''

    def _join_run(self) -> None:
        """
        Joins the chunks of the short appends at the end into one.
        """
        count = len(self._steps)
        if count > 1:
            self._chunks[-count:] = [''.join(self._chunks[-count:])]
        self._steps.clear()
        self._run_size = 0

    @_locked
    def __str__(self) -> str:
        """
        Returns the content of the buffer.
        """
        return self._joined()

    @_locked
    def size(self) -> int:
        """
        Returns the size of the buffer.

        :rtype: int
        :return: The size of the buffer in bytes.
        """
        return self._size

    @_locked
    def head(self, bytes: int) -> str:
        """
        Returns the number of given bytes from the head of the buffer.
        The buffer remains unchanged.

        :type  bytes: int
        :param bytes: The number of bytes to return; all if it is negative.
        """
        text = self._joined()
        return text if bytes < 0 else text[:bytes]

    @_locked
    def tail(self, bytes: int) -> str:
        """
        Returns the number of given bytes from the tail of the buffer.
        The buffer remains unchanged.

        :type  bytes: int
        :param bytes: The number of bytes to return.
        """
        if bytes <= 0:
            return ''
        chunks = self._chunks
        first = len(chunks)
        missing = bytes
        if self._run_size <= missing:  # all chunks of the short appends at the end
            first -= len(self._steps)
            missing -= self._run_size
        while missing > 0 and first:
            first -= 1
            missing -= len(chunks[first])
        parts = chunks[first:]
        if missing < 0:  # only the end of the first chunk
            parts[0] = parts[0][-missing:]
        return ''.join(parts)

    @_locked
    def pop(self, bytes: int) -> str:
        """
        Like :class:`head()`, but also removes the head from the buffer.

        :type  bytes: int
        :param bytes: The number of bytes to return and remove; all if it
            is negative.
        """
        chunks = self._chunks
        count = self._size if bytes < 0 else min(bytes, self._size)
        covered = taken = 0
        while taken < count:
            taken += len(chunks[covered])
            covered += 1
        if taken > count:  # the last of the covered chunks is split
            last = chunks[covered - 1]
            cut = len(last) - (taken - count)
            head = ''.join([*chunks[: covered - 1], last[:cut]])
            chunks[:covered] = [last[cut:]]
        else:
            head = ''.join(chunks[:covered])
            del chunks[:covered]
        self._size -= count
        # Keep the steps of the chunks of short appends that are left.
        del self._steps[: max(0, len(self._steps) - len(chunks))]
        self._run_size = min(self._run_size, self._size)
        if self.io is not None:
            self.io.seek(0)
            self.io.truncate()
            self.io.writelines(chunks)
        for item in self.monitors:
            item[2] = max(0, item[2] - len(head))
        return head

    @_locked
    def append(self, data: str) -> None:
        """
        Appends the given data to the buffer, and triggers all connected
        monitors, if any of them match the buffer content.

        :type  data: str
        :param data: The data that is appended.
        """
        if self.io is not None:
            self.io.write(data)
        if len(data) >= _SMALL:
            self._join_run()
            self._chunks.append(data)
        elif data:
            chunks, steps = self._chunks, self._steps
            chunks.append(data)
            steps.append(0)
            self._run_size += len(data)
            if self._run_size >= _SMALL:
                self._join_run()
            while len(steps) >= _MERGE and steps[-_MERGE] == steps[-1]:
                chunks[-_MERGE:] = [''.join(chunks[-_MERGE:])]
                steps[-_MERGE:] = [steps[-1] + 1]
        self._size += len(data)
        if not self.monitors:
            return

        # Check whether any of the monitoring regular expressions matches.
        # If it does, we need to disable that monitor until the matching
        # data is no longer in the buffer. We accomplish this by keeping
        # track of the position of the last matching byte.
        size = self.size()
        start = min(max(item[2], size - item[3]) for item in self.monitors)
        offset = max(0, start - _CONTEXT)
        text = self.tail(size - offset)
        for item in self.monitors:
            regex_list, callback, bytepos, limit = item
            bytepos = max(bytepos, size - limit)
            for i, regex in enumerate(regex_list):
                match = regex.search(text, bytepos - offset)
                if match is not None:
                    item[2] = offset + match.end()
                    callback(i, match)

    @_locked
    def clear(self) -> None:
        """
        Removes all data from the buffer.
        """
        if self.io is not None:
            self.io.seek(0)
            self.io.truncate()
        self._chunks = []
        self._steps.clear()
        self._size = self._run_size = 0
        for item in self.monitors:
            item[2] = 0

    @_locked
    def add_monitor(
        self,
        pattern: str | re.Pattern[str] | Iterable[str | re.Pattern[str]],
        callback: Callable[[int, re.Match[str]], object],
        limit: int = 80,
    ) -> None:
        """
        Calls the given function whenever the given pattern matches the
        buffer.

        Arguments passed to the callback are the index of the match, and
        the match object of the regular expression. The positions in the
        match object refer to the searched end of the buffer.

        :type  pattern: str|re.Pattern|list(str|re.Pattern)
        :param pattern: One or more regular expressions.
        :type  callback: callable
        :param callback: The function that is called.
        :type  limit: int
        :param limit: The maximum size of the tail of the buffer
                      that is searched, in number of bytes.
        """
        self.monitors.append([to_regexs(pattern), callback, 0, limit])

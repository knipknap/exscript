import string
import sys
import threading
import unittest
from functools import partial
from io import StringIO
from tempfile import TemporaryFile

from hypothesis import given, settings
from hypothesis import strategies as st

from Exscript.util.buffer import MonitoredBuffer

TEXT = string.ascii_letters * 100

# Operations on a buffer: append the given number of characters, or call the
# method with the given count.
operations = st.one_of(
    st.tuples(st.just('append'), st.integers(0, 3) | st.integers(0, 2100)),
    st.tuples(st.sampled_from(['pop', 'head', 'tail']), st.integers(-1, 2200)),
    st.tuples(st.sampled_from(['str', 'clear']), st.none()),
)


class bufferTest(unittest.TestCase):
    CORRELATE = MonitoredBuffer

    def testConstructor(self):
        self.assertIsNone(MonitoredBuffer().io)
        with TemporaryFile() as f:
            MonitoredBuffer(f)

    def testSize(self):
        b = MonitoredBuffer()
        self.assertEqual(b.size(), 0)
        b.append('foo')
        self.assertEqual(b.size(), 3)
        b.append('bar')
        self.assertEqual(b.size(), 6)

    def testHead(self):
        b = MonitoredBuffer()
        self.assertEqual(str(b), '')
        self.assertEqual(b.head(0), '')
        self.assertEqual(b.head(10), '')

        b.append('foobar')
        self.assertEqual(str(b), 'foobar')
        self.assertEqual(b.head(0), '')
        self.assertEqual(b.head(1), 'f')
        self.assertEqual(b.head(6), 'foobar')
        self.assertEqual(b.head(10), 'foobar')

    def testTail(self):
        b = MonitoredBuffer()
        self.assertEqual(str(b), '')
        self.assertEqual(b.tail(0), '')
        self.assertEqual(b.tail(10), '')

        b.append('foobar')
        self.assertEqual(str(b), 'foobar')
        self.assertEqual(b.tail(0), '')
        self.assertEqual(b.tail(1), 'r')
        self.assertEqual(b.tail(6), 'foobar')
        self.assertEqual(b.tail(10), 'foobar')

    def testPop(self):
        b = MonitoredBuffer()
        self.assertEqual(str(b), '')
        self.assertEqual(b.pop(0), '')
        self.assertEqual(str(b), '')
        self.assertEqual(b.pop(10), '')
        self.assertEqual(str(b), '')

        b.append('foobar')
        self.assertEqual(str(b), 'foobar')
        self.assertEqual(b.pop(0), '')
        self.assertEqual(str(b), 'foobar')
        self.assertEqual(b.pop(2), 'fo')
        self.assertEqual(str(b), 'obar')

        b.append('doh')
        self.assertEqual(b.pop(10), 'obardoh')
        self.assertEqual(str(b), '')

    def testAppend(self):
        b = MonitoredBuffer()
        self.assertEqual(str(b), '')
        b.append('foo')
        self.assertEqual(str(b), 'foo')
        b.append('bar')
        self.assertEqual(str(b), 'foobar')
        b.append('doh')
        self.assertEqual(str(b), 'foobardoh')

    def testClear(self):
        b = MonitoredBuffer()
        self.assertEqual(str(b), '')
        b.append('foo')
        self.assertEqual(str(b), 'foo')
        b.clear()
        self.assertEqual(str(b), '')
        b.clear()
        self.assertEqual(str(b), '')

    def testAddMonitor(self):
        b = MonitoredBuffer()

        # Set the monitor callback up.
        def monitor_cb(thedata, *args, **kwargs):
            thedata['args'] = args
            thedata['kwargs'] = kwargs

        data = {}
        b.add_monitor('abc', partial(monitor_cb, data))

        # Test some non-matching data.
        b.append('aaa')
        self.assertEqual(data, {})
        b.append('aaa')
        self.assertEqual(data, {})

        # Test some matching data.
        b.append('abc')
        self.assertEqual(len(data.get('args')), 2)
        self.assertEqual(data.get('args')[0], 0)
        self.assertEqual(data.get('args')[1].group(0), 'abc')
        self.assertEqual(data.get('kwargs'), {})

        # Make sure that the same monitor is not called again.
        data.pop('args')
        data.pop('kwargs')
        b.append('bbb')
        self.assertEqual(data, {})

        # Test some matching data.
        b.append('abc')
        self.assertEqual(len(data.get('args')), 2)
        self.assertEqual(data.get('args')[0], 0)
        self.assertEqual(data.get('args')[1].group(0), 'abc')
        self.assertEqual(data.get('kwargs'), {})

    def testAcrossAppends(self):
        b = MonitoredBuffer()
        for data in 'abc', 'd' * 2000, 'ef', 'g':
            b.append(data)
        text = 'abc' + 'd' * 2000 + 'efg'
        self.assertEqual(b.size(), len(text))
        self.assertEqual(b.tail(5), 'ddefg')
        self.assertEqual(b.tail(2004), text[-2004:])
        self.assertEqual(b.pop(2), 'ab')
        self.assertEqual(b.pop(2002), 'c' + 'd' * 2000 + 'e')
        self.assertEqual(b.head(-1), 'fg')
        self.assertEqual(b.pop(-1), 'fg')
        self.assertEqual((b.size(), str(b), b.tail(1)), (0, '', ''))

    def testManyShortAppends(self):
        b = MonitoredBuffer()
        text = TEXT[:5000]
        for char in text:
            b.append(char)
            self.assertEqual(b.tail(3), text[: b.size()][-3:])
        self.assertEqual(b.tail(5000), text)
        self.assertLess(len(b._chunks), 25)  # joined, not one string per append

    @settings(max_examples=300, deadline=None)
    @given(st.lists(operations, max_size=40))
    def testLikeAString(self, ops):
        io = StringIO()
        b = MonitoredBuffer(io)
        text = ''
        for n, (op, count) in enumerate(ops):
            if op == 'append':
                data = TEXT[n : n + count]
                b.append(data)
                text += data
            elif op == 'pop':
                head = text if count < 0 else text[:count]
                self.assertEqual(b.pop(count), head)
                text = text[len(head) :]
            elif op == 'head':
                self.assertEqual(b.head(count), text if count < 0 else text[:count])
            elif op == 'tail':
                self.assertEqual(b.tail(count), text[-count:] if count > 0 else '')
            elif op == 'str':
                self.assertEqual(str(b), text)
            else:
                b.clear()
                text = ''
            self.assertEqual(b.size(), len(text))
            self.assertEqual(io.getvalue(), text)
        self.assertEqual(b.tail(len(text)), text)

    def testAppendWhileReading(self):
        switch_interval = sys.getswitchinterval()
        self.addCleanup(sys.setswitchinterval, switch_interval)
        sys.setswitchinterval(1e-6)
        b = MonitoredBuffer()
        piece = '0123456789'

        def write():
            for _ in range(20000):
                b.append(piece)

        writer = threading.Thread(target=write)
        writer.start()
        self.addCleanup(writer.join)
        while writer.is_alive():
            tail = b.tail(25)
            self.assertEqual(tail, (piece * 3)[len(piece * 3) - len(tail) :])
            self.assertEqual(b.size() % len(piece), 0)
        writer.join()
        self.assertEqual(str(b), piece * 20000)

    def testMonitorMatchesAcrossAppends(self):
        b = MonitoredBuffer()
        matches = []
        b.add_monitor('abc', lambda index, match: matches.append(match.group()))
        b.append('x' * 2000 + 'ab')
        b.append('c')
        self.assertEqual(matches, ['abc'])

    def testMonitorAfterPop(self):
        b = MonitoredBuffer()
        matches = []
        b.add_monitor('abc', lambda index, match: matches.append(match.group()))
        b.append('xxabc')
        b.pop(5)  # e.g. expect() consumed the data
        b.append('abc')
        self.assertEqual(matches, ['abc', 'abc'])

    def testMonitorSeesContextBeforeTheTail(self):
        b = MonitoredBuffer()
        matches = []
        b.add_monitor(r'(?<=foo)bar\b', lambda index, match: matches.append(match.group()), limit=3)
        b.append('x' * 1000 + 'foo')
        b.append('bar')
        self.assertEqual(matches, ['bar'])


def suite():
    return unittest.TestLoader().loadTestsFromTestCase(bufferTest)


if __name__ == '__main__':
    unittest.TextTestRunner(verbosity=2).run(suite())

import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock, MagicMock
from urllib.error import HTTPError
from ournotes_bot.sources.haneoka.pt_history import PtHistoryReader
from ournotes_bot.domain.public_queries import PublicQueryError

START = 1800000000000
EVENT = SimpleNamespace(server='jp', event_id='10', start_ms=START, end_ms=START+3600000)
TARGET = SimpleNamespace(profile='1000', name='测试', value=99, rank=1, observed_ms=START+10000, detail={'x': 1})


def page(q, frames, *, cursor=None, watermark=200):
    return {k: q[k] for k in ('version', 'region', 'eventId', 'startAtMs', 'endAtMs', 'throughMs')} | dict(
        finalAtMs=EVENT.end_ms+300000, fromMs=q['fromMs'], watermark=watermark, frames=frames, nextCursor=cursor)


def frame(seq, stamp, rows, status='complete'):
    return dict(seq=seq, observedAtMs=stamp, status=status, rowCount=100, identityCount=100, rows=rows)


class PtHistoryReaderTests(unittest.TestCase):
    def read(self, fetch):
        reader = PtHistoryReader('https://example.invalid', 'a'*32, {'jp'}, fetch=fetch)
        return reader.frames(EVENT, [TARGET], START, START+10000, time.monotonic()+5)

    def test_disabled_and_origin_scope(self):
        base = dict(OURNOTES_PT_HISTORY_READ='1', OURNOTES_PT_HISTORY_ORIGIN='https://example.invalid',
                    OURNOTES_PT_HISTORY_READ_TOKEN='a'*32, OURNOTES_PT_HISTORY_REGIONS='jp,kr')
        with patch.dict(os.environ, {}, clear=True): self.assertIsNone(PtHistoryReader.configured())
        with patch.dict(os.environ, base, clear=True): self.assertEqual(PtHistoryReader.configured().regions, {'jp','kr'})
        for bad in ('http://example.invalid', 'https://a@host', 'https://host/path', 'https://host?token=x', 'https://host#x', 'https://host\\x'):
            with patch.dict(os.environ, base | {'OURNOTES_PT_HISTORY_ORIGIN':bad}, clear=True): self.assertIsNone(PtHistoryReader.configured())

    def test_pagination_order_duplicate_zero_and_dispute(self):
        def fetch(q,_):
            if 'cursor' not in q:
                return page(q,[frame(1,START+1000,[[0,2,1,'0']]),frame(2,START+3000,[[0,1,1,'10']])],cursor='next')
            return page(q,[frame(3,START+2000,[],status='failed'),frame(4,START+3000,[],status='disputed'),
                           frame(5,START+10000,[[0,1,1,'99']])])
        rows = self.read(fetch)
        self.assertEqual([f.stamp for f in rows],[START+1000,START+2000,START+3000,START+10000]); self.assertEqual(rows[0].rows['1000'].score,0)
        self.assertEqual(rows[0].rows['1000'].position,2); self.assertEqual(rows[0].rows['1000'].rank,1)
        self.assertTrue(rows[1].unreliable); self.assertTrue(rows[2].unreliable); self.assertFalse(rows[2].rows)
        self.assertEqual(rows[-1].rows['1000'].detail,{'x':1})

    def test_partial_position_unknown_still_checks_rank(self):
        def fetch(q, _):
            return page(q, [frame(1, TARGET.observed_ms, [[0, None, rank, '99']], 'partial')])

        rank = TARGET.rank
        entry = self.read(fetch)[0].rows[TARGET.profile]
        self.assertIsNone(entry.position)
        self.assertEqual(entry.score, TARGET.value)
        rank = 2
        with self.assertRaises(PublicQueryError) as error:
            self.read(fetch)
        self.assertEqual(error.exception.status, 'no_history')

    def test_bad_scope_watermark_and_bounds_fail_closed(self):
        for change in ({'region':'tw'}, {'version':2}, {'fromMs':START+1}, {'throughMs':START+1}, {'watermark':0}, {'frames':[frame(1,START,[[0,None,1,'9']])]}, {'frames':[frame(1,START,[[0,1,1,'9']],status=[])]}):
            with self.subTest(change=change), self.assertRaises(PublicQueryError):
                self.read(lambda q,_:page(q,[frame(1,START,[[0,1,1,'1']])])|change)
        with self.assertRaises(PublicQueryError):
            self.read(lambda q,_: page(q,[frame(1 if 'cursor' not in q else 2,START,[[0,1,1,'1']])],cursor='next',watermark=200 if 'cursor' not in q else 201))
        with self.assertRaises(PublicQueryError):
            self.read(lambda q,_:page(q,[frame(1,START,[[0,1,1,'1']])]*129))

    def test_http_429_and_never_follow_redirects(self):
        reader=PtHistoryReader('https://example.invalid','a'*32,{'jp'})
        for code in (429,404,301,401):
            opener=Mock(); opener.open.side_effect=HTTPError('https://example.invalid',code,'error',None,None)
            with patch('ournotes_bot.sources.haneoka.pt_history.build_opener',return_value=opener), self.assertRaises(PublicQueryError) as cm:
                reader.frames(EVENT,[TARGET],START,START+10000,time.monotonic()+5)
            self.assertEqual(cm.exception.status,'rate_limited' if code==429 else 'no_history')
            self.assertEqual(opener.open.call_count,1)

    def test_complete_head_missing_is_not_whole_board_dropout(self):
        rows = self.read(lambda q,_: page(q,[frame(1,START,[[0,1,1,'1']]),frame(2,START+1000,[])]))
        self.assertFalse(rows[0].complete)
        self.assertFalse(rows[1].complete)
        self.assertFalse(rows[1].rows)

    def test_page_limit_rejects_truncated_history(self):
        seen = []
        def fetch(q,_):
            n = len(seen)+1
            seen.append(n)
            return page(q,[frame(n,START+n,[[0,1,1,str(n)]])],cursor=str(n))
        with self.assertRaises(PublicQueryError):
            self.read(fetch)
        self.assertEqual(len(seen),8)

    def test_slow_stream_has_no_subsequent_read_after_deadline(self):
        reader=PtHistoryReader('https://example.invalid','a'*32,{'jp'})
        opener=MagicMock(); reply=opener.open.return_value.__enter__.return_value
        reply.status=200
        reply.headers.get_content_type.return_value='application/json'
        reply.read1.return_value=b'x'
        # Simulate one read advancing monotonic beyond the shared budget.
        with patch('ournotes_bot.sources.haneoka.pt_history.build_opener',return_value=opener), patch(
                'ournotes_bot.sources.haneoka.pt_history.time.monotonic',side_effect=[0,0,0,6]), self.assertRaises(PublicQueryError):
            reader.frames(EVENT,[TARGET],START,START+10000,5)
        self.assertEqual(reply.read1.call_count,1)

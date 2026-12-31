"""Opt-in, private Haneoka head-100 history. This reader never polls game data."""
import json
import os
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from ...domain.player_watch import Entry, Frame
from ...domain.public_queries import PublicQueryError

_MAX_BYTES = 1024 * 1024
_MAX_PAGES = 8
_ID = re.compile(r'[1-9][0-9]{0,19}\Z')
_TOKEN = re.compile(r'[A-Za-z0-9_-]{32,128}\Z')
_REGIONS = {'jp', 'tw', 'en', 'kr'}
_STATUSES = {'complete', 'partial', 'empty', 'invalid', 'failed', 'disputed'}


def _error(status='no_history'):
    return PublicQueryError(status, '暂无该时段的 PT 观测。' if status != 'rate_limited' else '来源限流，请稍后重试。')


def _number(v):
    return type(v) is int and 0 <= v < 2**53


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class PtHistoryReader:
    def __init__(self, origin, token, regions, *, fetch=None):
        self._url = origin + '/internal/pt-history/v1'
        self._token = token
        self.regions = frozenset(regions)
        self._fetch = fetch or self._download

    @classmethod
    def configured(cls):
        if os.environ.get('OURNOTES_PT_HISTORY_READ') != '1':
            return None
        origin = os.environ.get('OURNOTES_PT_HISTORY_ORIGIN', '')
        token = os.environ.get('OURNOTES_PT_HISTORY_READ_TOKEN', '')
        regions = set(os.environ.get('OURNOTES_PT_HISTORY_REGIONS', '').split(',')) & _REGIONS
        try:
            u = urlsplit(origin)
            if (u.scheme != 'https' or not u.hostname or u.username is not None or u.password is not None
                    or u.path or u.query or u.fragment or u.geturl() != origin or not _TOKEN.fullmatch(token) or not regions):
                return None
            _ = u.port
            if any(ord(c) < 33 or ord(c) > 126 for c in origin) or '\\' in origin:
                return None
        except ValueError:
            return None
        return cls(origin, token, regions)

    def _download(self, payload, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _error()
        request = Request(self._url, json.dumps(payload, separators=(',', ':')).encode(),
                          {'Authorization': 'Bearer ' + self._token, 'Content-Type': 'application/json'}, method='POST')
        try:
            with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=min(remaining, 5)) as reply:
                if reply.status != 200 or reply.headers.get_content_type() != 'application/json':
                    raise _error()
                chunks, size = [], 0
                while time.monotonic() <= deadline:
                    chunk = reply.read1(min(64 * 1024, _MAX_BYTES + 1 - size))
                    if time.monotonic() > deadline:
                        raise _error()
                    if not chunk:
                        return json.loads(b''.join(chunks))
                    size += len(chunk)
                    if size > _MAX_BYTES:
                        raise _error()
                    chunks.append(chunk)
                raise _error()
        except HTTPError as exc:
            raise _error('rate_limited' if exc.code == 429 else 'no_history') from None
        except (HTTPException, URLError, TimeoutError, OSError, ValueError):
            raise _error() from None

    def frames(self, event, targets, start, end, deadline):
        uids = tuple(e.profile for e in targets)
        if (event.server not in self.regions or not 1 <= len(uids) <= 11 or len(set(uids)) != len(uids)
                or any(not isinstance(v, str) or not _ID.fullmatch(v) for v in uids)
                or not _number(start) or not _number(end) or not event.start_ms <= start <= end):
            raise _error()
        request = dict(version=1, region=event.server, eventId=event.event_id, startAtMs=event.start_ms,
                       endAtMs=event.end_ms, fromMs=start, throughMs=end, uids=list(uids))
        previous, identity, observed, cursors = 0, None, {}, set()
        for _ in range(_MAX_PAGES):
            if time.monotonic() > deadline:
                raise _error()
            doc = self._fetch(request.copy(), deadline)
            if (not isinstance(doc, dict) or any(doc.get(k) != request[k] for k in ('version', 'region', 'eventId', 'startAtMs', 'endAtMs', 'throughMs'))
                    or type(doc.get('version')) is not int or not _number(doc.get('watermark'))
                    or not _number(doc.get('fromMs')) or doc['fromMs'] != start
                    or not _number(doc.get('finalAtMs')) or doc['finalAtMs'] < event.end_ms
                    or 'nextCursor' not in doc or not isinstance(doc.get('frames'), list) or len(doc['frames']) > 128):
                raise _error()
            scope = doc['watermark'], doc['fromMs'], doc['finalAtMs']
            if identity is not None and scope != identity:
                raise _error()
            identity = scope
            for raw in doc['frames']:
                if (not isinstance(raw, dict) or not _number(raw.get('seq')) or not previous < raw['seq'] <= scope[0]
                        or not _number(raw.get('observedAtMs')) or not scope[1] <= raw['observedAtMs'] <= end
                        or not isinstance(raw.get('status'), str) or raw['status'] not in _STATUSES or not _number(raw.get('rowCount'))
                        or not _number(raw.get('identityCount')) or not 0 <= raw['identityCount'] <= raw['rowCount'] <= 100
                        or not isinstance(raw.get('rows'), list) or len(raw['rows']) > min(len(uids), raw['identityCount'])):
                    raise _error()
                previous, stamp, status = raw['seq'], raw['observedAtMs'], raw['status']
                if ((status == 'complete' and (raw['rowCount'], raw['identityCount']) != (100, 100))
                        or (status not in {'complete', 'partial'} and raw['rows'])):
                    raise _error()
                rows, positions = {}, set()
                for row in raw['rows']:
                    if not isinstance(row, list) or len(row) != 4:
                        raise _error()
                    index, position, rank, score = row
                    if (not _number(index) or index >= len(uids) or uids[index] in rows
                            or not _number(rank) or not 1 <= rank <= 100
                            or (status == 'complete' and (not _number(position) or not rank <= position <= 100 or position in positions))
                            or (status == 'partial' and position is not None)
                            or not isinstance(score, str) or not re.fullmatch(r'0|[1-9][0-9]{0,15}', score) or not _number(int(score))):
                        raise _error()
                    positions.add(position)
                    target = targets[index]
                    value = int(score)
                    detail = None
                    if stamp == target.observed_ms:
                        ordinal = getattr(target, 'position', None)
                        if (value != target.value or rank != target.rank
                                or position is not None and ordinal is not None and position != ordinal):
                            raise _error()
                        detail = getattr(target, 'detail', None)
                    rows[uids[index]] = Entry(position, rank, value, target.name, detail)
                # A complete head certifies ordinal positions in this page, not
                # absence from the whole board; never infer whole-board dropout.
                frame = Frame(stamp, rows, False, unreliable=status not in {'complete', 'partial'})
                prior = observed.get(stamp)
                if prior is not None and prior != frame:
                    frame = Frame(stamp, {}, False, unreliable=True)
                observed[stamp] = frame
            cursor = doc.get('nextCursor')
            if cursor is None:
                return [observed[t] for t in sorted(observed)]
            if not isinstance(cursor, str) or not 1 <= len(cursor) <= 512 or cursor in cursors or not doc['frames']:
                raise _error()
            cursors.add(cursor)
            request['cursor'] = cursor
        raise _error()

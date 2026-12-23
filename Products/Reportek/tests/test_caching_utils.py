"""The cache header helpers of the caching operations."""

import datetime
import unittest
from unittest.mock import Mock, patch

import dateutil.tz
from OFS.Folder import Folder
from ZPublisher.HTTPResponse import HTTPResponse

from Products.Reportek.caching import utils

LAST = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dateutil.tz.tzutc())
LAST_HTTP = "Fri, 02 Jan 2026 03:04:05 GMT"


class HeadersTest(unittest.TestCase):
    def setUp(self):
        self.response = HTTPResponse()
        self.response.setHeader("Last-Modified", "old")

    def header(self, name):
        return self.response.getHeader(name)

    def test_do_not_cache(self):
        utils.setCacheHeaders(None, None, self.response)
        self.assertIsNone(self.header("Last-Modified"))
        self.assertEqual(
            "max-age=0, must-revalidate, private", self.header("Cache-Control")
        )
        self.assertTrue(self.header("Expires"))

    def test_cache_in_browser(self):
        utils.setCacheHeaders(None, None, self.response, lastModified=LAST)
        self.assertEqual(LAST_HTTP, self.header("Last-Modified"))
        self.assertEqual(
            "max-age=0, must-revalidate, private", self.header("Cache-Control")
        )
        utils.cacheInBrowser(None, None, self.response)
        self.assertIsNone(self.header("Last-Modified"))

    def test_cache_in_proxy(self):
        utils.setCacheHeaders(
            None, None, self.response, smaxage=60, lastModified=LAST, vary="Cookie"
        )
        self.assertEqual(LAST_HTTP, self.header("Last-Modified"))
        self.assertEqual("Cookie", self.header("Vary"))
        self.assertEqual(
            "max-age=0, s-maxage=60, must-revalidate", self.header("Cache-Control")
        )
        utils.cacheInProxy(None, None, self.response, 60)
        self.assertIsNone(self.header("Last-Modified"))

    def test_cache_in_browser_and_proxy(self):
        utils.setCacheHeaders(
            None,
            None,
            self.response,
            maxage=30,
            smaxage=60,
            lastModified=LAST,
            vary="Cookie",
        )
        self.assertEqual(LAST_HTTP, self.header("Last-Modified"))
        self.assertEqual("Cookie", self.header("Vary"))
        self.assertEqual(
            "max-age=30, s-maxage=60, proxy-revalidate, public",
            self.header("Cache-Control"),
        )
        utils.cacheInBrowserAndProxy(None, None, self.response, 30)
        self.assertIsNone(self.header("Last-Modified"))
        self.assertEqual(
            "max-age=30, proxy-revalidate, public", self.header("Cache-Control")
        )

    def test_cached_response(self):
        response = Mock()
        request = object()
        body = utils.cachedResponse(
            None, request, response, 200, {"Content-Type": "text/html"}, "page"
        )
        self.assertEqual("page", body)
        response.setStatus.assert_called_once_with(200)
        response.setHeader.assert_any_call("Content-Type", "text/html")
        response.setHeader.assert_any_call(
            "X-RAMCache", utils.PAGE_CACHE_KEY, literal=1
        )
        response.enableHTTPCompression.assert_called_once_with(request, disable=True)
        utils.cachedResponse(None, request, response, 200, {}, "page", gzip=True)
        response.enableHTTPCompression.assert_called_with(request)

    def test_not_modified(self):
        self.response.setHeader("Expires", "x")
        self.response.setHeader("Cache-Control", "x")
        self.assertEqual("", utils.notModified(None, None, self.response))
        self.assertEqual(304, self.response.getStatus())
        for name in ("Last-Modified", "Expires", "Cache-Control"):
            self.assertIsNone(self.header(name))


class Request(dict):
    def __init__(self, headers=None, **form):
        super().__init__(form)
        self.headers = headers or {}

    def getHeader(self, name, default=None):
        return self.headers.get(name, default)


class ChecksTest(unittest.TestCase):
    @patch("Products.Reportek.caching.utils.getUtility")
    def test_cache_stop(self, getUtility):
        self.assertTrue(utils.cacheStop(Request(REQUEST_METHOD="POST"), "rule"))
        self.assertFalse(utils.cacheStop(Request(REQUEST_METHOD="GET"), "rule"))
        stop = Request(REQUEST_METHOD="GET", SearchableText="x")
        self.assertEqual({"SearchableText"}, utils.cacheStop(stop, "rule"))
        getUtility.return_value = None
        self.assertFalse(utils.cacheStop(stop, "rule"))

    def test_is_modified(self):
        self.assertTrue(utils.isModified(Request(), None))
        self.assertTrue(utils.isModified(Request(), LAST))
        since = {"If-Modified-Since": LAST_HTTP + "; length=1"}
        self.assertFalse(utils.isModified(Request(since), LAST))
        later = LAST + datetime.timedelta(seconds=5)
        self.assertTrue(utils.isModified(Request(since), later))
        bad = {"If-Modified-Since": "not a date"}
        self.assertTrue(utils.isModified(Request(bad), LAST))
        # only an etag: nothing to compare
        self.assertFalse(utils.isModified(Request({"If-None-Match": "x"}), LAST))

    def test_is_modified_naive_date(self):
        since = {"If-Modified-Since": LAST_HTTP}
        naive = datetime.datetime(2026, 1, 2)
        with patch.object(utils, "logger") as logger:
            self.assertFalse(utils.isModified(Request(since), naive))
        self.assertTrue(logger.exception.called)


class HelpersTest(unittest.TestCase):
    def test_format_and_parse(self):
        self.assertEqual(LAST_HTTP, utils.formatDateTime(LAST))
        self.assertEqual(LAST, utils.parseDateTime(LAST_HTTP))
        local = utils.parseDateTime("2026-01-02 03:04:05")
        self.assertEqual(dateutil.tz.tzlocal(), local.tzinfo)
        self.assertIsNone(utils.parseDateTime("not a date"))

    def test_expiration(self):
        now = datetime.datetime.now()
        self.assertLess(utils.getExpiration(0), now)
        self.assertGreater(utils.getExpiration(60), now)

    def test_context(self):
        folder = Folder("f")
        item = Mock(__parent__=folder)
        self.assertIs(folder, utils.getContext(item))
        self.assertIs(folder, utils.getContext(folder, marker=utils.IFolder))
        orphan = Mock(__parent__=None)
        self.assertIsNone(utils.getContext(orphan))

    def test_last_modified(self):
        self.assertIsNone(utils.getLastModified(object(), lastModified=False))
        self.assertIsNone(utils.getLastModified(object()))
        naive = datetime.datetime(2026, 1, 2, 3, 4, 5)
        with patch.object(utils, "ILastModified") as adapter:
            adapter.return_value = Mock(return_value=naive)
            self.assertEqual(dateutil.tz.tzlocal(), utils.getLastModified(1).tzinfo)
            adapter.return_value = Mock(return_value=LAST)
            self.assertEqual(LAST, utils.getLastModified(1))
            adapter.return_value = Mock(return_value=None)
            self.assertIsNone(utils.getLastModified(1))

    def test_last_modified_annotation(self):
        self.assertIsNone(utils.getLastModifiedAnnotation(1, 2, lastModified=False))
        annotations = {}
        get = patch.object(utils, "getLastModified", return_value=LAST)
        with patch.object(utils, "IAnnotations", return_value=annotations), get as g:
            self.assertEqual(LAST, utils.getLastModifiedAnnotation(1, 2))
            self.assertEqual(LAST, utils.getLastModifiedAnnotation(1, 2))
        g.assert_called_once_with(1, lastModified=True)
        self.assertEqual(LAST, annotations[utils.LASTMODIFIED_ANNOTATION_KEY])

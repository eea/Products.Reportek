"""The sort keys of Collection.get_children, and the latest reporting date of
the envelopes of a collection."""

import datetime
import operator
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from DateTime import DateTime

from Products.Reportek.Collection import (
    Collection,
    _normalize_sort_value,
    _raw_sort_value,
    _tie_breaker,
)


class Broken:
    def ISO8601(self):
        raise ValueError("no date")

    def __repr__(self):
        return "<Broken>"


class BrokenIso:
    def isoformat(self):
        raise ValueError("no date")

    def __repr__(self):
        return "<BrokenIso>"


class SortValueTest(unittest.TestCase):
    def test_raw_value(self):
        ob = SimpleNamespace(title="A", size=lambda: 3, broken=lambda: 1 / 0)
        self.assertEqual(
            "A", _raw_sort_value(ob, "title", operator.attrgetter("title"))
        )
        self.assertEqual(3, _raw_sort_value(ob, "size", None))  # called
        self.assertIsNone(_raw_sort_value(ob, "broken", None))
        self.assertEqual("A!", _raw_sort_value(ob, lambda o: o.title + "!", None))
        self.assertIsNone(_raw_sort_value(ob, lambda o: o.missing, None))
        failing = Mock(side_effect=AttributeError)
        self.assertEqual("A", _raw_sort_value(ob, "title", failing))  # falls back
        self.assertIsNone(_raw_sort_value(ob, "missing", None))

    def test_normalized_value(self):
        when = DateTime("2026/01/02 03:04:05 UTC")
        day = datetime.date(2026, 1, 2)
        self.assertEqual((3, None), _normalize_sort_value(None))
        self.assertEqual((0, 2.5), _normalize_sort_value(2.5))
        self.assertEqual((2, "true"), _normalize_sort_value("True"))
        self.assertEqual((1, when.ISO8601()), _normalize_sort_value(when))
        self.assertEqual((1, "2026-01-02"), _normalize_sort_value(day))
        self.assertEqual((4, "True"), _normalize_sort_value(True))  # not a number
        self.assertEqual((4, "<Broken>"), _normalize_sort_value(Broken()))
        self.assertEqual((4, "<BrokenIso>"), _normalize_sort_value(BrokenIso()))

    def test_kinds_sort_in_order(self):
        values = [None, "b", DateTime("2026/01/01"), 1, "A", object()]
        ranks = [r for r, _ in sorted(map(_normalize_sort_value, values[:-1]))]
        self.assertEqual([0, 1, 2, 2, 3], ranks)

    def test_tie_breaker(self):
        self.assertEqual("env1", _tie_breaker(Mock(getId=Mock(return_value="env1"))))
        nameless = Mock(getId=Mock(return_value=None))
        self.assertTrue(_tie_breaker(nameless).startswith("id-"))
        failing = Mock(getId=Mock(side_effect=AttributeError))
        self.assertTrue(_tie_breaker(failing).startswith("id-"))


class LatestReportingDateTest(unittest.TestCase):
    def setUp(self):
        self.col = Collection.__new__(Collection)
        self.col.getPhysicalPath = Mock(return_value=("", "de", "col"))

    def test_from_the_catalog(self):
        brain = Mock()
        brain.getObject.return_value = Mock(reportingdate="2026-01-02")
        catalog = Mock()
        catalog.searchResults.return_value = [brain]
        with patch("Products.Reportek.Collection.getToolByName", return_value=catalog):
            self.assertEqual("2026-01-02", self.col.get_latest_env_reportingdate())
            query = catalog.searchResults.call_args[1]
            self.assertEqual({"query": "/de/col", "depth": 1}, query["path"])
            self.assertEqual("reverse", query["sort_order"])
            brain.getObject.return_value = None
            self.assertIsNone(self.col.get_latest_env_reportingdate())
            catalog.searchResults.return_value = []
            self.assertIsNone(self.col.get_latest_env_reportingdate())

    def test_without_a_catalog(self):
        self.col.get_children = Mock(return_value=[Mock(reportingdate="2026-01-03")])
        with patch("Products.Reportek.Collection.getToolByName", return_value=None):
            self.assertEqual("2026-01-03", self.col.get_latest_env_reportingdate())
            self.col.get_children.return_value = []
            self.assertIsNone(self.col.get_latest_env_reportingdate())

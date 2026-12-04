"""A shapefile is converted with its .shx and .dbf only if the user may view
them, and only with the ones next to it."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from AccessControl import Unauthorized
from Acquisition import Implicit
from zExceptions import BadRequest

from Products.Reportek.Converter import LocalHttpConverter


class Envelope(Implicit):
    def __init__(self, **files):
        self.files = files

    def _getOb(self, id, default=None):
        return self.files.get(id, default)


class File(Implicit):
    def __init__(self, id, viewable=True):
        self.id = id
        self.viewable = viewable


def a_file(name, viewable=True):
    return File(name, viewable)


class ShapefileCompanionTest(unittest.TestCase):
    def convert(self, envelope, error=None, name="map.shp"):
        converter = LocalHttpConverter(
            "shp", "", "/convert/shp", ["application/shp"], "", "", "", ""
        )
        # as Zope gives it: the shapefile wrapped in the envelope holding it
        shp = File(name).__of__(envelope)
        security = SimpleNamespace(checkPermission=lambda perm, obj: obj.viewable)
        with patch(
            "Products.Reportek.Converter.getSecurityManager", return_value=security
        ), patch("Products.Reportek.Converter.requests.post") as post, patch.object(
            LocalHttpConverter,
            "get_local_http_converters_url",
            return_value="u",
            create=True,
        ), patch.object(
            LocalHttpConverter, "get_file_data", side_effect=lambda obj: obj.id
        ):
            if error is None:
                converter.convert(shp, "shp", extra_params="")
            else:
                with self.assertRaises(error):
                    converter.convert(shp, "shp", extra_params="")
                # nothing is sent to the conversion service
                post.assert_not_called()
        return post

    def test_companions_the_user_may_view_are_sent(self):
        post = self.convert(
            Envelope(**{"map.shx": a_file("map.shx"), "map.dbf": a_file("map.dbf")})
        )
        files = post.call_args[1]["files"]
        self.assertEqual((files["shx"], files["dbf"]), ("map.shx", "map.dbf"))

    def test_a_companion_the_user_may_not_view_is_not_sent(self):
        envelope = Envelope(
            **{"map.shx": a_file("map.shx"), "map.dbf": a_file("map.dbf", False)}
        )
        self.convert(envelope, error=Unauthorized)

    def test_a_missing_companion(self):
        self.convert(Envelope(**{"map.shx": a_file("map.shx")}), error=BadRequest)

    def test_a_name_with_several_dots(self):
        envelope = Envelope(
            **{
                "a.shx": a_file("a.shx"),
                "a.dbf": a_file("a.dbf"),
                "a.b.shx": a_file("a.b.shx"),
                "a.b.dbf": a_file("a.b.dbf"),
            }
        )
        post = self.convert(envelope, name="a.b.shp")
        files = post.call_args[1]["files"]
        self.assertEqual((files["shx"], files["dbf"]), ("a.b.shx", "a.b.dbf"))

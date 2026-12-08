# -*- coding: utf-8 -*-
# The contents of this file are subject to the Mozilla Public
# License Version 1.1 (the "License"); you may not use this file
# except in compliance with the License. You may obtain a copy of
# the License at http://www.mozilla.org/MPL/
#
# Software distributed under the License is distributed on an "AS
# IS" basis, WITHOUT WARRANTY OF ANY KIND, either express or
# implied. See the License for the specific language governing
# rights and limitations under the License.
#
# The Original Code is Reportek version 1.0.
#
# The Initial Developer of the Original Code is European Environment
# Agency (EEA).  Portions created by Finsiel are
# Copyright (C) European Environment Agency.  All
# Rights Reserved.
#
# Contributor(s):
# Soren Roug, EEA

"""Generic functions module"""

# from AccessControl.PermissionRole import rolesForPermissionOn
import base64
import json
import logging
import operator
import inspect
import os
from functools import wraps
import re
import string
import sys
import tempfile
import time
import traceback
from copy import deepcopy
from datetime import datetime
from gzip import GzipFile
from html import escape as html_escape
from io import IOBase
from pathlib import Path

from zExceptions import BadRequest, Forbidden
from AccessControl.ImplPython import rolesForPermissionOn
from AccessControl.SecurityInfo import ModuleSecurityInfo
from AccessControl.SecurityManagement import (
    getSecurityManager,
    newSecurityManager,
    setSecurityManager,
)
from AccessControl.users import UnrestrictedUser as BaseUnrestrictedUser
from Acquisition import aq_get, aq_parent
from Acquisition.interfaces import IAcquirer
from DateTime import DateTime
from plone.keyring.interfaces import IKeyManager
from plone.registry.interfaces import IRegistry
from zope.component import getUtility
from zope.datetime import rfc1123_date
from zope.interface import implementer
from zope.interface.interfaces import ComponentLookupError
from ZPublisher import zpublish
from ZPublisher.Iterators import IUnboundStreamIterator

from Products.Five import BrowserView
from Products.Reportek import config
from Products.Reportek.config import XLS_HEADINGS, ZIP_CACHE_PATH
from Products.Reportek.constants import DEFAULT_CATALOG
from Products.Reportek.constants import REGISTRY
from Products.Reportek.permissions import reportek_dataflow_admin

security = ModuleSecurityInfo("Products.Reportek.RepUtils")

_marker = []  # Create a new marker object.
_tool_interface_registry = {}


class UnrestrictedUser(BaseUnrestrictedUser):
    """Unrestricted user that still has an id."""

    def getId(self):
        """Return the ID of the user."""
        return self.getUserName()


def formatException(self, error):
    """
    Format and return the specified exception information as a string.

    This implementation builds the complete stack trace, combining
    traceback.format_exception and traceback.format_stack.
    """
    lines = traceback.format_exception(*error)
    if error[2]:
        lines[1:1] = traceback.format_stack(error[2].tb_frame.f_back)
    return "".join(lines)


logger = logging.getLogger("Reportek.RepUtils")
# logger.setLevel(logging.DEBUG)

# logging.Formatter.formatException = formatException

bad_chars = (
    " ,+&;()[]{}\xc4\xc5\xc1\xc0\xc2\xc3"
    "\xe4\xe5\xe1\xe0\xe2\xe3\xc7\xe7\xc9\xc8\xca\xcb"
    "\xc6\xe9\xe8\xea\xeb\xe6\xcd\xcc\xce\xcf\xed\xec"
    "\xee\xef\xd1\xf1\xd6\xd3\xd2\xd4\xd5\xd8\xf6\xf3"
    "\xf2\xf4\xf5\xf8\x8a\x9a\xdf\xdc\xda\xd9\xdb\xfc"
    "\xfa\xf9\xfb\xdd\x9f\xfd\xff\x8e\x9e"
)

good_chars = (
    "___________AAAAAAaaaaaaCcEEEEEeeeeeIIIIiiiiNnOOOOOOooooooSssUUUUuuuuYYyyZz"
)

TRANSMAP = str.maketrans(bad_chars, good_chars)


def copy_file(infile, outfile):
    """Read binary data from infile and write it to outfile
    infile and outfile may be strings, in which case a file with that
    name is opened, or filehandles, in which case they are accessed
    directly.
    """
    if isinstance(infile, str):
        instream = open(infile, "rb")
        close_in = 1
    else:
        instream = infile
        close_in = 0

    if isinstance(outfile, str):
        outstream = open(outfile, "wb")
        close_out = 1
    else:
        outstream = outfile
        close_out = 0

    blocksize = 2 << 16
    block = instream.read(blocksize)
    outstream.write(block)
    while len(block) == blocksize:
        block = instream.read(blocksize)
        outstream.write(block)
    if close_in:
        instream.close()
    if close_out:
        outstream.close()


@implementer(IUnboundStreamIterator)
class StreamIterator:
    """The body of a response that is sent while it is read.

    response.write() does not send anything: under WSGI the publisher keeps
    what was written in memory, twice, and sends it when the request is done.
    Only a body that is an iterator like this one is streamed, so the files
    are returned with it, which holds the file open until it is sent.
    """

    def __init__(self, chunks, close=None):
        self._chunks = iter(chunks)
        self._close = close

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self._chunks)
        except BaseException:
            self.close()
            raise

    def close(self):
        """Called by the server when the response is done, and when it fails."""
        close, self._close = self._close, None
        if close is not None:
            close()


def iter_file_data(in_file, chunk_size=131072, close_when_done=False):
    try:
        while True:
            chunk = in_file.read(chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        if close_when_done and hasattr(in_file, "close"):
            in_file.close()


def read_file_chunked(in_file, chunk_size=131072):
    f = in_file.open("rb")
    try:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        f.close()


def cleanup_id(name):
    """Cleanup an id
    Should be more thorough and e.g. remove trailing dots/spaces
    """
    if type(name) is str:
        try:
            name = name.encode("ascii")
        except UnicodeEncodeError as e:
            name = name[: e.start].encode("ascii")
    if isinstance(name, bytes):
        name = name.decode("ascii", errors="ignore")
    name = name.translate(TRANSMAP)
    valid_fn_chars = "-_.() %s%s" % (string.ascii_letters, string.digits)
    return "".join(c for c in name if c in valid_fn_chars)


def generate_id(template):
    """Generate a unique string"""
    if template != "" and template is not None:
        template = cleanup_id(template)
    else:
        template = ""
    k = int(time.time())
    id = b""
    for x in range(4):
        id = bytes([k & 0xFF]) + id
        k >>= 8
    id = base64.encodebytes(id)
    if isinstance(id, bytes):
        id = id.decode("ascii", errors="ignore")
    # Remove /=\n characters and translate
    id = id.lower().translate(TRANSMAP)
    id = id.replace("/", "").replace("=", "").replace("\n", "")
    return template + id


def xmlEncode(p_string):
    """Encode the XML reserved chars"""
    if isinstance(p_string, bytes):
        l_tmp = p_string.decode("utf-8")
    elif isinstance(p_string, str):
        l_tmp = p_string
    else:
        l_tmp = str(p_string)
    l_tmp = l_tmp.replace("&", "&amp;")
    l_tmp = l_tmp.replace("<", "&lt;")
    l_tmp = l_tmp.replace('"', "&quot;")
    l_tmp = l_tmp.replace("'", "&apos;")
    l_tmp = l_tmp.replace(">", "&gt;")
    return l_tmp


# encode to UTF-8 from user encoding


def utGMLEncode(p_str, p_str_enc):
    """Giving a string and an encoding, returns the string encoded to UTF-8
    If no encoding is provided it will assume as input encoding UTF-8

    Also special characters that might appear in GML files are escaped
    """
    if p_str_enc == "":
        l_tmp = str(str(p_str), errors="replace")
    else:
        l_tmp = str(str(p_str), "%s" % p_str_enc, errors="replace")
    l_tmp = l_tmp.encode("utf8", "replace")

    # xml entities
    l_tmp = l_tmp.replace("&", "&amp;")
    l_tmp = l_tmp.replace("<", "&lt;")
    l_tmp = l_tmp.replace('"', "&quot;")
    l_tmp = l_tmp.replace("'", "&apos;")
    l_tmp = l_tmp.replace(">", "&gt;")

    # Microsoft Word entities
    l_tmp = l_tmp.replace("—", "-")
    l_tmp = l_tmp.replace("–", "-")
    l_tmp = l_tmp.replace("‘", "'")
    l_tmp = l_tmp.replace("’", "'")
    l_tmp = l_tmp.replace(" ", " ")
    l_tmp = l_tmp.replace("´", "'")
    l_tmp = l_tmp.replace("“", "&quot;")
    l_tmp = l_tmp.replace("”", "&quot;")
    l_tmp = l_tmp.replace("§", "-")
    l_tmp = l_tmp.replace("¤", " ")
    l_tmp = l_tmp.replace("«", "&quot;")
    l_tmp = l_tmp.replace("»", "&quot;")
    l_tmp = l_tmp.replace("…", "...")
    l_tmp = l_tmp.replace("•", "* ")

    return l_tmp


def asciiEncode(p_value):
    """Gets a value and returns a string"""
    if p_value is not None:
        return str(str(p_value), "latin-1").encode("ascii", "replace")
    else:
        return ""


def utf8Encode(p_str):
    """encodes a string to UTF-8"""
    return p_str.encode("utf8")


def to_utf8(s):
    """In Python 3, return string as-is (str is already Unicode).
    For bytes input, decode to string."""
    if isinstance(s, bytes):
        return s.decode("utf-8")
    return s


def utConvertToList(something):
    """Convert to list"""
    ret = something
    if not something:
        return []
    if isinstance(something, str):
        ret = [something]
    return ret


def utConvertListToLines(values):
    """Takes a list of values and returns a value for a textarea control"""
    if len(values) == 0:
        return ""
    else:
        return "\r\n".join(values)


def utConvertLinesToList(value):
    """Takes a value from a textarea control and returns a list of values"""
    if isinstance(value, list):
        return value
    elif not value:
        return []
    else:
        values = []
        for v in value.split("\r\n"):
            if v != "":
                values.append(v)
    return values


def utIsSubsetOf(first_list, second_list):
    """returns true if the first list is a subset of the second"""
    for l_element in utConvertToList(first_list):
        if l_element not in second_list:
            return 0
    return 1


def utSortByAttr(p_obj_list, p_attr, p_sort_order=0):
    """Sort a list of objects by one of the attributes"""
    l_temp = list(
        zip(
            [getattr(obj, p_attr) for obj in p_obj_list],
            range(len(p_obj_list)),
            p_obj_list,
        )
    )
    l_temp.sort()
    if p_sort_order:
        l_temp.reverse()
    return [item[-1] for item in l_temp]


def utSortKey(p_value):
    """Sort key placing missing values last instead of raising"""
    return (p_value is None, p_value)


def utSortListByAttr(p_obj_list, p_attr, p_sort_order=0):
    """Sort a list of objects by one of the attributes"""
    # sort on the attribute only; the items themselves (usually dicts) are
    # not orderable, so they must never take part in the comparison
    reverse = bool(p_sort_order)
    try:
        return sorted(
            p_obj_list,
            key=lambda p_obj_item: utSortKey(p_obj_item[p_attr]),
            reverse=reverse,
        )
    except TypeError:
        # values of mixed types are not orderable either
        return sorted(
            p_obj_list,
            key=lambda p_obj_item: utSortKey(
                None if p_obj_item[p_attr] is None else str(p_obj_item[p_attr])
            ),
            reverse=reverse,
        )


def utTruncString(s, p_size=50):
    # get a string and returns only a number of size characters
    if len(s) > p_size:
        return "%s..." % s[:p_size]
    else:
        return s


def utSortObjsListByAttr(p_list, p_attr, p_desc=1):
    """Sort a list of objects by an attribute value."""
    p_list.sort(key=operator.attrgetter(p_attr), reverse=bool(p_desc))
    return p_list


def utSortObjsListByMethod(p_list, p_method, p_desc=1):
    """Sort a list of objects by calling a method on each object."""

    def get_method_result(obj):
        return getattr(obj, p_method)()

    p_list.sort(key=get_method_result, reverse=bool(p_desc))
    return p_list


def utSortByMethod(p_obj_list, p_attr, p_date, p_sort_order=0):
    """Sort a list of objects by the result of one of their functions."""
    l_temp = map(
        None,
        list(
            map(
                lambda x, y: getattr(x, y)(),
                p_obj_list,
                (p_attr,) * len(p_obj_list),
            )
        ),
        range(len(p_obj_list)),
        p_obj_list,
        (p_date,) * len(p_obj_list),
    )
    l_temp = [x for x in l_temp if x[0] < x[3]]
    l_temp.sort()
    if p_sort_order:
        l_temp.reverse()
    return list(map(operator.getitem, l_temp, (-2,) * len(l_temp)))


def parse_template(template, dict={}):
    """Make some text from a template file."""
    if dict is not None:
        try:
            text = string.Template(template)
            result = text.substitute(dict)
            return to_utf8(result)
        except (TypeError, ValueError, KeyError) as error:
            logger.exception(error)
            raise Exception("An error occurred while generating this file")


def safe_redirect_url(url, context, default=None):
    """``url`` if it stays on this site, otherwise ``default`` (the URL of
    ``context``).

    Relative paths are kept; absolute http(s) URLs only on the host of the
    request. Anything else (other hosts, ``//host`` or more slashes,
    backslashes, other schemes) gives ``default``.
    """
    from urllib.parse import urlsplit

    if default is None:
        default = context.absolute_url()
    if not isinstance(url, str):
        return default
    url = url.strip()
    if not url or "\\" in url or any(ord(c) < 32 for c in url):
        return default
    # browsers read any number of leading slashes as the start of a host
    if url.startswith("//"):
        return default
    parts = urlsplit(url)
    if not parts.scheme and not parts.netloc:
        return url
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return default
    request = getattr(context, "REQUEST", None)
    site = (request.get("SERVER_URL") if request is not None else "") or ""
    site_host = urlsplit(site or context.absolute_url()).netloc
    if site_host and parts.netloc.lower() == site_host.lower():
        return url
    return default


def utGetTemp():
    """return the system temp dir"""
    if sys.platform == "win32":
        return os.getenv("TEMP")
    else:
        return "/tmp"


def getFilename(filename):
    """return only the filename, removing the path"""
    return filename.split("\\")[-1]


def createTempFile(p_file, p_filename=""):
    """create a file in system temp dir"""
    if hasattr(p_file, "filename"):
        l_data = p_file.read()
        l_filename = cookId(p_file)
    else:
        l_data = p_file
        l_filename = p_filename
    file_temp = open(os.path.join(utGetTemp(), l_filename), "wb")
    file_temp.write(l_data)
    file_temp.close()


def deleteTempFile(filename):
    """delete a file from the system temp dir"""
    os.unlink(os.path.join(utGetTemp(), "%s" % filename))


def cookId(file):
    """generate a file ID"""
    if hasattr(file, "filename"):
        filename = file.filename
        id = filename[
            max(
                filename.rfind("/"),
                filename.rfind("\\"),
                filename.rfind(":"),
            )
            + 1 :
        ]
        return id
    return file


def extractURLs(s):
    """find all the URLs from a string"""
    return re.findall("(?P<url>http[s]?://[-_&;,?:~=%#+/.0-9a-zA-Z]+)", s)


class TmpFile:
    def __init__(self, data):
        self.fname = tempfile.mktemp()
        if isinstance(data, str):
            data = data.encode("utf-8")
        with open(self.fname, "w+b") as f:
            f.write(data)

    def __str__(self):
        return self.fname

    __repr__ = __str__

    def __del__(self):
        os.unlink(self.fname)


def temporary_named_copy(source_file):
    tmp_file = tempfile.NamedTemporaryFile()
    for chunk in iter_file_data(source_file):
        tmp_file.write(chunk)
    tmp_file.flush()
    return tmp_file


def check_file_edit(obj, action):
    """For a file of an envelope: the envelope's check of a reporter's action
    that changes it (see EnvelopeInstance._check_file_edit). Nothing for a
    file outside an envelope."""
    from Acquisition import aq_inner, aq_parent

    parent = aq_parent(aq_inner(obj))
    check = getattr(parent, "_check_file_edit", None)
    if check is not None:
        check(action)


LINK_SCHEMES = ("http", "https", "ftp", "ftps", "mailto")
_SCHEME = re.compile(r"^([a-z][a-z0-9+.\-]*):")


def is_safe_link_url(url):
    """Whether a link that a user gives may be shown as a link: a relative
    URL or one with a scheme of LINK_SCHEMES (not javascript:, data: ...)."""
    if not isinstance(url, str):
        return False
    # browsers ignore these when they read the scheme
    bare = "".join(c for c in url if ord(c) > 32 and ord(c) != 127).lower()
    match = _SCHEME.match(bare)
    if match is None:
        # no scheme: relative, unless a ':' before any '/', '?' or '#'
        return ":" not in re.split(r"[/?#]", bare, maxsplit=1)[0]
    return match.group(1) in LINK_SCHEMES


def check_link_url(url):
    """Refuse a link URL that is not is_safe_link_url (an empty one is kept)."""
    if url and not is_safe_link_url(url):
        raise BadRequest(
            "The link must start with http://, https://, ftp:// or mailto:"
        )
    return url


# A stored file is shown by the browser as the uploader made it. One that the
# browser could show as a page gets a sandbox, so that nothing in it acts as
# the site with the session of the user who opens it:
# - an XML document keeps the origin of the site, so that its same-site XSL
#   stylesheet still loads, but nothing in it runs (no scripts, no forms) and
#   it loads nothing from other sites: a stylesheet can read other XML of the
#   site with the session of the user (XSLT document()) and must not be able
#   to send it elsewhere;
# - any other page (HTML, SVG, a type that is not one of PLAIN_CONTENT_TYPES)
#   may run its scripts, its forms and its popups, as if on a site of its own.
XML_DOCUMENT_POLICY = (
    "sandbox allow-same-origin; default-src 'self';"
    " style-src 'self' 'unsafe-inline'; img-src 'self' data:;"
    " object-src 'none'; base-uri 'none'"
)
ISOLATED_PAGE_POLICY = (
    "sandbox allow-scripts allow-forms allow-popups"
    " allow-popups-to-escape-sandbox allow-modals allow-downloads"
)

# Types a browser does not show as a page: no policy, which would stop the
# browser's PDF viewer.
PLAIN_CONTENT_TYPES = frozenset(
    (
        "application/pdf",
        "application/octet-stream",
        "application/json",
        "application/zip",
        "application/x-zip-compressed",
        "application/gzip",
        "application/x-gzip",
        "application/x-7z-compressed",
        "application/x-rar-compressed",
        "application/vnd.rar",
        "application/x-tar",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/vnd.ms-access",
        "application/rtf",
        "application/vnd.google-earth.kmz",
        "text/plain",
        "text/csv",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/bmp",
        "image/tiff",
        "image/webp",
    )
)
PLAIN_CONTENT_TYPE_PREFIXES = (
    "application/vnd.openxmlformats-officedocument.",
    "application/vnd.oasis.opendocument.",
)
XML_CONTENT_TYPES = frozenset(("text/xml", "application/xml"))
# what browsers show as HTML, never as an XML document
PAGE_XML_CONTENT_TYPES = frozenset(
    ("application/xhtml+xml", "image/svg+xml", "application/vnd.wap.xhtml+xml")
)
_MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")


def file_content_policy(content_type):
    """The Content-Security-Policy for a stored file of this type, or None.

    Browsers read a Content-Type with commas as a list and use its last type,
    so anything but one well-formed type is treated as a page."""
    value = (content_type or "").strip().lower()
    media_type = value.split(";")[0].strip()
    if "," in value or not _MEDIA_TYPE.match(media_type):
        return ISOLATED_PAGE_POLICY
    if media_type in PAGE_XML_CONTENT_TYPES:
        return ISOLATED_PAGE_POLICY
    # before the plain types: an office type can end in +xml
    if media_type in XML_CONTENT_TYPES or media_type.endswith("+xml"):
        return XML_DOCUMENT_POLICY
    if media_type in PLAIN_CONTENT_TYPES or media_type.startswith(
        PLAIN_CONTENT_TYPE_PREFIXES
    ):
        return None
    return ISOLATED_PAGE_POLICY


def set_file_security_headers(response, content_type):
    """A stored file is sent as its type says, never guessed by the browser,
    with the policy of file_content_policy."""
    response.setHeader("X-Content-Type-Options", "nosniff")
    policy = file_content_policy(content_type)
    if policy:
        response.setHeader("Content-Security-Policy", policy)


# HTML that is not the site's (the output of the QA services, the HTML of a
# feedback) is shown on a page of the site in a frame, as a page in the
# sandbox of ISOLATED_PAGE_POLICY: its scripts run, as if on a site of their
# own. A link the user clicks in it opens in the page.
FRAMED_PAGE_POLICY = ISOLATED_PAGE_POLICY + " allow-top-navigation-by-user-activation"
FRAME_SANDBOX = FRAMED_PAGE_POLICY[len("sandbox ") :]
# the styles of the pages of the site, the HTML was made to be shown in them
FRAMED_PAGE_STYLESHEETS = (
    ("++resource++static/eionet/screen.css", "screen"),
    ("++resource++static/eionet/print.css", "print"),
    ("/styles/eionet2007.css", "screen"),
)


def _site_url(context):
    return context.getPhysicalRoot().absolute_url()


def framed_page(context, base_url):
    """The start and the end of the page that shows HTML in a frame
    (framed_page_frame), the HTML goes between them. Its links are relative
    to base_url, as on the page the HTML was shown in before."""
    site = _site_url(context)
    links = "".join(
        '<link rel="stylesheet" type="text/css" href="{}" media="{}" />'.format(
            html_escape(href if href.startswith("/") else site + "/" + href),
            media,
        )
        for href, media in FRAMED_PAGE_STYLESHEETS
    )
    start = (
        "<!DOCTYPE html>\n"
        '<html><head><meta charset="utf-8" />'
        '<base href="{base}" />{links}'
        # the HTML is as high as it is, in the frame
        "<style>body {{ padding: 0; }} #workarea {{ margin: 0;"
        " min-height: 0 !important; height: auto !important; }}</style>"
        '</head><body class="fullscreen framed-page"><div id="workarea">'
    ).format(base=html_escape(base_url), links=links)
    end = (
        '</div><script type="text/javascript" src="{}"></script></body></html>'
    ).format(html_escape(site + "/++resource++static/framed_page.js"))
    return start, end


def set_framed_page_headers(response):
    response.setHeader("Content-Type", "text/html; charset=utf-8")
    response.setHeader("X-Content-Type-Options", "nosniff")
    response.setHeader("Content-Security-Policy", FRAMED_PAGE_POLICY)


def framed_page_frame(context, src, title="Content"):
    """The frame, for a page of the site, that shows the framed_page at src.
    It takes the height of the page it shows."""
    return (
        '<iframe class="framed-page" src="{src}" sandbox="{sandbox}"'
        ' title="{title}" style="width: 100%; height: 600px; border: 0;">'
        "</iframe>"
        '<script type="text/javascript" src="{script}"></script>'
    ).format(
        src=html_escape(src),
        sandbox=FRAME_SANDBOX,
        title=html_escape(title),
        script=html_escape(
            _site_url(context) + "/++resource++static/framed_page_host.js"
        ),
    )


def service_url(obj):
    """The URL of obj for the services Reportek calls (QA, converters): on
    config.REPORTEK_SITE_URL when it is set, not on the host the request
    names (its Host header), which a service would then call."""
    # a method of an object (the xml of an envelope): that of the object
    if inspect.ismethod(obj):
        return "%s/%s" % (service_url(obj.__self__), obj.__name__)
    if not config.REPORTEK_SITE_URL:
        return obj.absolute_url()
    return config.REPORTEK_SITE_URL + obj.absolute_url_path()


def http_response_with_file(
    request, response, data_file, content_type, file_size, file_mtime
):
    """Set the headers of the response with a file and return its body.

    The caller returns the body, which sends data_file and closes it. The
    file is closed here when there is no body to send.
    """
    try:
        # HTTP If-Modified-Since header handling.
        header = request.get_header("If-Modified-Since", None)
        if header is not None:
            header = header.split(";")[0]
            # Some proxies seem to send invalid date strings for this
            # header. If the date string is not valid, we ignore it
            # rather than raise an error to be generally consistent
            # with common servers such as Apache (which can usually
            # understand the screwy date string as a lucky side effect
            # of the way they parse it).
            # This happens to be what RFC2616 tells us to do in the face of an
            # invalid date.
            try:
                mod_since = int(DateTime(header).timeTime())
            except Exception:
                mod_since = None
            if mod_since is not None:
                last_mod = int(file_mtime)
                if last_mod > 0 and last_mod <= mod_since:
                    # Set header values since apache caching will return
                    # Content-Length of 0 in response if size is not set here
                    response.setHeader("Last-Modified", rfc1123_date(file_mtime))
                    response.setHeader("Content-Type", content_type)
                    response.setHeader("Content-Length", file_size)
                    # a cache keeps the headers it has unless told others
                    set_file_security_headers(response, content_type)
                    response.setStatus(304)
                    data_file.close()
                    return ""

        response.setHeader("Last-Modified", rfc1123_date(file_mtime))
        response.setHeader("Content-Type", content_type)
        response.setHeader("Content-Length", file_size)
        set_file_security_headers(response, content_type)
    except BaseException:
        data_file.close()
        raise

    if isinstance(data_file, IOBase) and not isinstance(data_file, GzipFile):
        # Zope hands a file to the server (wsgi.file_wrapper), which sends it
        # from its own loop and closes it, so no thread of ours waits for a
        # slow client. A GzipFile is not sent like this, as the server
        # measures a file by reading it to the end.
        return data_file
    return StreamIterator(iter_file_data(data_file), data_file.close)


def iter_ofs_file_data(ofs_file):
    data = ofs_file.data

    if isinstance(data, str):
        yield data

    else:
        while data is not None:
            yield data.data
            data = data.__next__


def ofs_file_content_tmp(ofs_file):
    tmp_data = tempfile.NamedTemporaryFile()
    if ofs_file.meta_type == "File (Blob)":
        with ofs_file.data_file.open() as f:
            for chunk in iter_file_data(f):
                tmp_data.write(chunk)
    elif ofs_file.meta_type == "File":
        for chunk in iter_ofs_file_data(ofs_file):
            tmp_data.write(chunk)
    else:
        raise ValueError("Unknown meta_type %r" % ofs_file.meta_type)
    tmp_data.seek(0)
    return tmp_data


def _mime_types():
    mime_types = _load_json("mime_types.json")
    return mime_types


def extension(accepted_mime_types):
    for ext, mimes in mime_types.items():
        for mime in mimes:
            if mime in accepted_mime_types:
                return ext


def _load_json(name):
    with open(os.path.join(os.path.dirname(__file__), name), "rb") as f:
        return json.load(f)


def inline_replace(x):
    x["uri"] = x["uri"].replace("eionet.eu.int", "eionet.europa.eu")
    return x


mime_types = _mime_types()


def discard_utf8_bom(body):
    if isinstance(body, bytes):
        bom = b"\xef\xbb\xbf"
    else:
        bom = "\xef\xbb\xbf"
    if body.startswith(bom):
        return body[3:]
    else:
        return body


def replace_keys(replace_items, obj):
    """
    Replace keys of a dict
    :param replace_items: dict with keys and replacements
    :param obj: dict where to replace
    :return: modified dict
    """
    if obj:
        for key, replacement in replace_items.items():
            if key in obj:
                obj[replacement] = obj.pop(key)
    return obj


def fix_json_from_id(obj_original):
    """
    Replace keys from json to set the right json format, used in
     SatelliteRegistryManagement class
    :param obj_original: python dict
    :return: the dict in the corect format
    """
    if not obj_original:
        return {}

    obj = deepcopy(obj_original)

    # Replace keys to set the right json format
    obj = replace_keys(
        {
            "oldcompany_account": "Former_Company_no_2007-2010",
            "company_id": "id",
            "representative": "euLegalRepresentativeCompany",
            "users": "contactPersons",
            "businessprofile": "businessProfile",
            "undertaking_type": "@type",
        },
        obj,
    )

    # Replace legal representative format
    if obj["euLegalRepresentativeCompany"]:
        obj["euLegalRepresentativeCompany"] = replace_keys(
            {
                "vatnumber": "vatNumber",
                "contact_last_name": "contactPersonLastName",
                "contact_first_name": "contactPersonFirstName",
                "contact_email": "contactPersonEmailAddress",
            },
            obj["euLegalRepresentativeCompany"],
        )

    # Replace legal representative address format
    if obj["euLegalRepresentativeCompany"]:
        obj["euLegalRepresentativeCompany"]["address"] = replace_keys(
            {"zipcode": "zipCode"},
            obj["euLegalRepresentativeCompany"]["address"],
        )

    # Replace address format
    obj["address"] = replace_keys({"zipcode": "zipCode"}, obj["address"])

    # Replace contact persons format
    for person in obj["contactPersons"]:
        replace_keys(
            {
                "username": "userName",
                "first_name": "firstName",
                "last_name": "lastName",
                "email": "emailAddress",
            },
            person,
        )

    # Replace businessProfile
    obj["businessProfile"] = replace_keys(
        {"highleveluses": "highLevelUses"}, obj["businessProfile"]
    )

    date_created = obj.get("date_created")
    if date_created:
        try:
            pr_date = datetime.strptime(date_created, "%d/%m/%Y").isoformat()
        except ValueError:
            pr_date = None

        obj["portal_registration_date"] = pr_date

    # Delete unused keys
    unused = [
        "country_code",
        "date_created",
        "date_updated",
        "candidates",
        "collection_id",
        "oldcompany_verified",
        "oldcompany_extid",
    ]
    for key in unused:
        obj.pop(key, None)

    return obj


def write_xls_header(sheet):
    """Write the xls header"""
    for head in XLS_HEADINGS:
        column = XLS_HEADINGS.index(head)
        sheet.write(0, column, head[0])
        yield head[1], column


def write_xls_data(data, sheet, header, row):
    """Write data to sheet"""
    for key in list(header.keys()):
        value = data.get(key)
        if isinstance(value, list):
            value = ",".join(value)
            if len(value) > 32000:
                value = (value[:32000] + "..") if len(value) > 32000 else value
        sheet.write(row, header.get(key), value)


MIGRATED_MESSAGE = (
    "Reporting for this obligation has moved to another platform, so this"
    " envelope can no longer be changed."
)

CLOSED_MESSAGE = (
    "Reporting for this obligation is closed, so this envelope can no longer"
    " be changed."
)


def frozen_message(context):
    """Why the content is read only, in terms of the lock that closed it."""
    active_locks = getattr(context, "active_locks", None)
    records = active_locks() if active_locks is not None else {}
    if any(record.get("kind") == "migrated" for record in records.values()):
        return MIGRATED_MESSAGE
    return CLOSED_MESSAGE


def refuse_when_frozen(method):
    """Refuse the decorated action while the envelope is frozen.

    Envelopes for a locked obligation stay readable, but only managers can
    still act on them, and not even they on a migrated one. Acquisition makes this usable on the
    envelope's documents and feedbacks too: is_frozen() is then acquired
    from the envelope containing them, and content with no envelope above
    it is never frozen.

    Code running under manage_as_owner is let through: that is an
    Application acting as the envelope's owner rather than the owner
    acting, and automatic work has to keep running on a locked envelope.
    """

    @wraps(method)
    def guarded(self, *args, **kwargs):  # noqa: D401
        if getattr(getattr(self, "REQUEST", None), "_reportek_as_owner", False):
            return method(self, *args, **kwargs)
        is_frozen = getattr(self, "is_frozen", None)
        if is_frozen is not None and is_frozen():
            # Forbidden, not Unauthorized: the user is signed in, and a
            # challenge would bounce them through the login form to the
            # front page without ever showing why.
            raise Forbidden(frozen_message(self))
        return method(self, *args, **kwargs)

    # The publisher maps request values by argument name; *args hides them.
    guarded.__signature__ = inspect.signature(method)
    return guarded


def manage_as_owner(func):
    """Decorator to be used by Applications to call methods as
    owner.
    """

    def inner(*args, **kwargs):
        request = args[0].REQUEST
        user_id = request["AUTHENTICATED_USER"].getUserName()
        if user_id != "Anonymous User":
            smanager = getSecurityManager()
            owner = args[0].getOwner()
            newSecurityManager(request, owner)
            # Application code, not the owner acting: passes the frozen guard.
            was_as_owner = getattr(request, "_reportek_as_owner", False)
            request._reportek_as_owner = True
            try:
                return func(*args, **kwargs)
            finally:
                request._reportek_as_owner = was_as_owner
                setSecurityManager(smanager)

    # Do not add @wraps: copying __doc__ over would publish these to the web.
    inner.__signature__ = inspect.signature(func)
    return inner


def execute_under_special_role(portal, role, function, *args, **kwargs):
    """Execute code under special role privileges.

    Example how to call::

        execute_under_special_role(
            portal,
            "Manager",
            doSomeNormallyNotAllowedStuff,
            source_folder,
            target_folder,
        )


    @param portal: Reference to ISiteRoot object whose access controls used

    @param function: Method to be called with special privileges

    @param role: User role for the security context when calling the
                 privileged code; e.g. "Manager".

    @param args: Passed to the function

    @param kwargs: Passed to the function
    """

    sm = getSecurityManager()

    try:
        try:
            # Clone the current user and assign a new role.
            # Note that the username (getId()) is left in exception
            # tracebacks in the error_log,
            # so it is an important thing to store.
            tmp_user = UnrestrictedUser(sm.getUser().getId(), "", [role], "")

            # Wrap the user in the acquisition context of the portal
            tmp_user = tmp_user.__of__(portal.acl_users)
            newSecurityManager(None, tmp_user)

            # Call the function
            return function(*args, **kwargs)

        except Exception:
            # If special exception handlers are needed, run them here
            raise
    finally:
        # Restore the old security manager
        setSecurityManager(sm)


def get_zip_cache():
    zc_path = ZIP_CACHE_PATH or CLIENT_HOME  # noqa
    zip_cache = Path(zc_path) / "zip_cache"
    if not zip_cache.is_dir():
        zip_cache.mkdir(parents=True, exist_ok=True)

    return zip_cache


def cleanup_zip_cache(days=7):
    """Cleanup the zip_cache"""
    zip_cache = get_zip_cache()
    removed = []
    # 60 minutes limit for temp files
    t_limit = time.time() - 3600
    # days limit for zip files
    z_limit = time.time() - int(days) * 86400
    for f in os.listdir(zip_cache):
        file_path = os.path.join(zip_cache, f)
        delete = os.stat(file_path).st_mtime < z_limit
        l_msg = (
            "Automatically removed file {} because it was older than {} days".format(
                f, days
            )
        )
        if f.endswith(".temp"):
            delete = os.stat(file_path).st_mtime < t_limit
            l_msg = "Automatically removed orphaned temp file {}".format(f)
        if delete:
            try:
                os.unlink(file_path)
                removed.append(f)
                logger.info(l_msg)
            except OSError as e:
                logger.warning("Unable to remove file: {} ({})".format(f, str(e)))
    print(("Cleanup done! Removed {} files".format(len(removed))))


class RemoteApplicationException(Exception):
    """Our own Remote Application exception."""

    pass


class CrashMe(BrowserView):
    """CrashMe view"""

    def __call__(self):
        raise RuntimeError("Crashing as requested by you")


def _mergedLocalRoles(object):
    """Returns a merging of object and its ancestors'
    __ac_local_roles__."""
    # Modified from AccessControl.User.getRolesInContext().
    merged = {}
    object = getattr(object, "aq_inner", object)
    while 1:
        if hasattr(object, "__ac_local_roles__"):
            dict = object.__ac_local_roles__ or {}
            if callable(dict):
                dict = dict()
            for k, v in list(dict.items()):
                if k in merged:
                    merged[k] = merged[k] + v
                else:
                    merged[k] = v
        if hasattr(object, "aq_parent"):
            object = object.aq_parent
            object = getattr(object, "aq_inner", object)
            continue
        if hasattr(object, "__self__"):
            object = object.__self__
            object = getattr(object, "aq_inner", object)
            continue
        break

    return deepcopy(merged)


class DFlowCatalogAware(object):
    """DFlowCatalogAware class to allow for reportek_dataflow_admin permission
    indexing.
    """

    _security_indexes = ("allowedAdminRolesAndUsers", "allowedRolesAndUsers")

    @zpublish(False)
    def allowedAdminRolesAndUsers(self):
        """
        Return a list of roles and users with reportek_dataflow_admin
        permission. Used by Catalog to filter out items you're not
        allowed to see.
        """
        ob = self
        allowed = {}
        for r in rolesForPermissionOn(reportek_dataflow_admin, ob):
            allowed[r] = 1
        localroles = _mergedLocalRoles(ob)
        for user, roles in list(localroles.items()):
            for role in roles:
                if role in allowed:
                    allowed["user:" + user] = 1
        if "Owner" in allowed:
            del allowed["Owner"]

        return list(allowed.keys())

    @zpublish(False)
    def reindexObjectSecurity(self, skip_self=False):
        """Reindex security-related indexes on the object."""
        catalog = getToolByName(self, DEFAULT_CATALOG, None)
        if catalog is None:
            return
        path = "/".join(self.getPhysicalPath())
        counter = 0
        for brain in catalog.searchResults(path=path):
            brain_path = brain.getPath()
            if brain_path == path and skip_self:
                continue
            # Get the object
            try:
                ob = brain._unrestrictedGetObject()
            except (AttributeError, KeyError):
                # don't fail on catalog inconsistency
                continue
            if ob is None:
                # BBB: Ignore old references to deleted objects.
                # Can happen only when using
                # catalog-getObject-raises off in Zope 2.8
                logger.warning(
                    "reindexObjectSecurity: Cannot get %s from catalog",
                    brain_path,
                )
                continue
            counter += 1
            # Recatalog with the same catalog uid.
            s = getattr(ob, "_p_changed", 0)
            catalog.catalog_object(ob, brain_path, self._security_indexes, 0)
            if s is None:
                ob._p_deactivate()


def parse_uri(uri, replace=False):
    """Use only http uris if QA http resources is checked in ReportekEngine
    props
    """
    if replace:
        new_uri = uri.replace("https://", "http://")
        logger.info("Original uri: %s has been replaced with uri: %s" % (uri, new_uri))
        uri = new_uri
    return uri


def encode_dict(dic):
    if isinstance(dic, str):
        return dic.encode("utf-8")
    elif isinstance(dic, dict):
        res = {}
        for key in dic:
            res[key.encode("utf-8")] = encode_dict(dic[key])
        return res
    elif isinstance(dic, list):
        new_l = []
        for e in dic:
            new_l.append(encode_dict(e))
        return new_l
    else:
        return dic


@security.private
def registerToolInterface(tool_id, tool_interface):
    """Register a tool ID for an interface

    This method can go away when getToolByName is going away
    """
    global _tool_interface_registry
    _tool_interface_registry[tool_id] = tool_interface


@security.private
def getToolInterface(tool_id):
    """Get the interface registered for a tool ID"""
    global _tool_interface_registry
    return _tool_interface_registry.get(tool_id, None)


def is_unwrapped(utility):
    """Check if the utility is unwrapped or wrapped to a wrong context."""
    parent = aq_parent(utility)

    if parent is None or len(parent.objectIds()) <= 2:
        return True


@security.public
def getToolByName(obj, name, default=_marker):
    """Get the tool, 'toolname', by acquiring it.

    o Application code should use this method, rather than simply
      acquiring the tool by name, to ease forward migration (e.g.,
      to Zope3).
    """
    tool_interface = _tool_interface_registry.get(name)

    if tool_interface is not None:
        try:
            utility = getUtility(tool_interface)
            # Site managers, except for five.localsitemanager, return unwrapped
            # utilities. If the result is something which is
            # acquisition-unaware but unwrapped we wrap it on the context.
            if (
                IAcquirer.providedBy(obj)
                and aq_parent(utility) is None
                and IAcquirer.providedBy(utility)
            ):
                utility = utility.__of__(obj)

            return utility
        except ComponentLookupError:
            # behave in backwards-compatible way
            # fall through to old implementation
            pass

    try:
        tool = aq_get(obj, name, default, 1)
    except AttributeError:
        if default is _marker:
            raise
        return default
    else:
        if tool is _marker:
            raise AttributeError(name)
        return tool


def _getAuthenticatedUser(self):
    return getSecurityManager().getUser()


def checkPermission(permission, obj):
    if not isinstance(permission, str):
        permission = permission.decode()
    return getSecurityManager().checkPermission(permission, obj)


# pylint: disable=dangerous-default-value


def load_template(name, context=None, _memo={}):
    """load the main template"""
    from App.Common import package_home

    import Products.Reportek
    from Products.PageTemplates.PageTemplateFile import PageTemplateFile

    if name not in _memo:
        base_path = package_home(Products.Reportek.__dict__)
        tpl = PageTemplateFile(os.path.join(base_path, name))
        _memo[name] = tpl

    if context is not None:
        return _memo[name].__of__(context)
    return _memo[name]


def datify(s):
    """Get a DateTime object from a string (or anything parsable by DateTime,
    a datetime.date, a datetime.datetime
    """
    if not isinstance(s, DateTime):
        if s == "None":
            s = None
        elif isinstance(s, datetime.datetime):
            s = DateTime(s.isoformat())
        elif isinstance(s, datetime.date):
            s = DateTime(s.year, s.month, s.day)
        elif s is not None:
            s = DateTime(s)

    return s


@implementer(IKeyManager)
class ThreadSafeKeyManagerProxy(object):
    """
    A thread-safe proxy for the ZODB-persistent KeyManager.
    Instead of registering a single ZODB object globally (which causes
    ReadConflictErrors across threads), this proxy dynamically fetches
    the KeyManager from the current thread's database connection.
    """

    def _get_real_manager(self):
        from plone.protect.utils import getRoot
        from zope.globalrequest import getRequest

        request = getRequest()
        if request is None:
            raise RuntimeError(
                "KeyManager proxy requires an active request. "
                "Cannot be used from background tasks or startup scripts."
            )

        root = getRoot(request)
        if root is None:
            # getRoot walks aq_parent which can fail for certain contexts
            # (e.g. /manage_main). Fall back to the request's PARENTS chain.
            parents = request.get("PARENTS", [])
            if parents:
                root = parents[-1]

        manager = getattr(root, "key_manager", None)
        if manager is None:
            manager = getattr(root, "_key_manager", None)
        return manager

    def __setitem__(self, key, value):
        self._get_real_manager()[key] = value

    def __getitem__(self, key):
        return self._get_real_manager()[key]

    def __contains__(self, key):
        return key in self._get_real_manager()

    def __iter__(self):
        return iter(self._get_real_manager())

    def get(self, key, default=None):
        return self._get_real_manager().get(key, default)

    def keys(self):
        return self._get_real_manager().keys()

    def values(self):
        return self._get_real_manager().values()

    def clear(self, ring="_system"):
        return self._get_real_manager().clear(ring)

    def rotate(self, ring="_system"):
        return self._get_real_manager().rotate(ring)

    def secret(self, ring="_system"):
        return self._get_real_manager().secret(ring)


@implementer(IRegistry)
class ThreadSafeRegistryProxy:
    """
    A thread-safe proxy for the ZODB-persistent portal_registry.

    Registering the persistent ``portal_registry`` directly in the GSM binds
    it to the connection opened by ``Zope2.app()`` during startup, which is
    never used to serve a request. That connection never advances its MVCC
    snapshot, so reads are frozen at process start, and objects modified
    through it join a transaction on the *startup* thread's transaction
    manager, which nothing commits again -- so writes are silently discarded.

    This is the same defect ``ThreadSafeKeyManagerProxy`` addresses for
    ``IKeyManager``. It stayed unnoticed for ``IRegistry`` because nearly every
    registry write happens during startup, where the arrangement works; the
    visible symptom was the pas.plugins.ldap memcached setting appearing to
    save in the ZMI, reverting to the startup value, and differing between
    instances.

    Unlike the KeyManager proxy, this one does *not* raise when there is no
    request: ``IRegistry`` is legitimately used at startup and by the console
    scripts (automatic_qa, auto_fallin, auto_cleanup, auto_env_cleanup,
    zip_cache_cleanup). In those single-threaded contexts the original object
    behaves correctly, so it is used as the fallback and behaviour there is
    unchanged.
    """

    def __init__(self, fallback):
        # The registry as seen from the startup connection. Used only when
        # there is no request to resolve against.
        self._fallback = fallback

    def _get_real_registry(self):
        """Resolve portal_registry on the current request's connection.

        Acquisition reaches the root from any published object, so this holds
        under virtual hosting too.
        """
        from zope.globalrequest import getRequest

        request = getRequest()
        if request is not None:
            parents = request.get("PARENTS") or []
            if parents:
                registry = getattr(parents[0], REGISTRY, None)
                if registry is not None:
                    return registry
        return self._fallback

    # -- IRegistry ---------------------------------------------------------

    @property
    def records(self):
        return self._get_real_registry().records

    def __getitem__(self, key):
        return self._get_real_registry()[key]

    def __setitem__(self, key, value):
        self._get_real_registry()[key] = value

    def __contains__(self, key):
        return key in self._get_real_registry()

    def get(self, key, default=None):
        return self._get_real_registry().get(key, default)

    def forInterface(self, interface, check=True, omit=(), prefix=None):
        return self._get_real_registry().forInterface(
            interface, check=check, omit=omit, prefix=prefix
        )

    def registerInterface(self, interface, omit=(), prefix=None):
        return self._get_real_registry().registerInterface(
            interface, omit=omit, prefix=prefix
        )

    # -- anything else plone.registry exposes ------------------------------

    def __getattr__(self, name):
        # Only reached when normal lookup fails, so the members above win.
        # Guard private names so a partially constructed proxy cannot recurse.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._get_real_registry(), name)

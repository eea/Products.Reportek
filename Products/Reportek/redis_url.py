"""The address of the Valkey / Redis that Zope shares between its pods.

REDIS_URL, with the optional REDIS_PASSWORD added as its password when it is
set (Valkey with requirepass); without it, REDIS_URL is used as is. Used by
the sessions, the CAS plugin and the registry cache.
"""

import os
from urllib.parse import quote, urlsplit, urlunsplit


def with_password(url, password):
    """url with password as its password, replacing any it has and keeping
    its user name; url as is when password is empty."""
    if not password:
        return url
    parts = urlsplit(url)
    userinfo, _, hostinfo = parts.netloc.rpartition("@")
    user = userinfo.split(":", 1)[0]
    netloc = f"{user}:{quote(password, safe='')}@{hostinfo}"
    return urlunsplit(parts._replace(netloc=netloc))


def redacted(url):
    """url with its password, if any, replaced by ***, for logging."""
    parts = urlsplit(url)
    userinfo, _, hostinfo = parts.netloc.rpartition("@")
    if ":" not in userinfo:
        return url
    user = userinfo.split(":", 1)[0]
    return urlunsplit(parts._replace(netloc=f"{user}:***@{hostinfo}"))


def redis_url(default=None):
    """REDIS_URL (default when it is not set), with REDIS_PASSWORD when set."""
    url = os.environ.get("REDIS_URL", default)
    if not url:
        return url
    return with_password(url, os.environ.get("REDIS_PASSWORD", ""))

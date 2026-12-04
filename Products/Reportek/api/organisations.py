"""The collections that the registry API acts on (BDR).

The registries manage the collections of the organisations, which are at
/<obligation>/<country>/<organisation>, all three report collections. The
API acts only on those, and only when the account calling it holds the
permission that the same change needs through the web.
"""

from AccessControl import getSecurityManager
from Acquisition import aq_base

from Products.Reportek.constants import METATYPE_COLLECTION


def is_id(value):
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and "/" not in value
        and "\\" not in value
        and not value.startswith("_")
    )


def _child_collection(parent, id):
    """The report collection ``id`` in ``parent`` (not acquired), or None."""
    if parent is None or not is_id(id):
        return None
    child = getattr(aq_base(parent), id, None)
    if getattr(child, "meta_type", None) != METATYPE_COLLECTION:
        return None
    return parent._getOb(id)


def obligation_collection(context, obligation):
    """The collection /<obligation>, or None."""
    return _child_collection(context.getPhysicalRoot(), obligation)


def country_collection(context, obligation, country):
    """The collection /<obligation>/<country>, or None."""
    return _child_collection(obligation_collection(context, obligation), country)


def organisation_collection(context, obligation, country, organisation):
    """The collection /<obligation>/<country>/<organisation>, or None."""
    return _child_collection(
        country_collection(context, obligation, country), organisation
    )


def allowed(permission, obj):
    """Whether the account calling the API holds the permission on obj."""
    return bool(getSecurityManager().checkPermission(permission, obj))

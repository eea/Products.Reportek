"""The answers of the registry, shared by the pods through Valkey/Redis.

Every pod keeps the answers of the registry in its own memory (plone.memoize),
so a user that reaches a pod that did not see them yet makes the pod ask the
registry again. This cache sits behind the memory of the pod: a pod that misses
asks Valkey before it asks the registry.

The answers decide what a user can access, so the cache keeps what the memory
of the pod keeps, no more:

* the key holds the window (time // interval) of the answer, as the key of the
  memory of the pod does, and the entry expires with the window: an answer is
  never older than the interval, in a pod or in Valkey;
* only the answers that the registry gave are stored, never a failure;
* an entry is signed (HMAC, with a key derived from SESSION_SECRET): what cannot
  be verified is a miss;
* Valkey that does not answer, or answers late, is a miss: the pod asks the
  registry as it did before, and after a few errors Valkey is left alone for a
  while. Nothing waits for Valkey for longer than a fraction of a second.

It is off unless REGISTRY_SHARED_CACHE is set. The address is
REGISTRY_CACHE_URL, or REDIS_URL (with REDIS_PASSWORD), the Valkey of the
sessions.
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import zlib
from time import sleep, time
from urllib.parse import urlsplit

from Products.Reportek.redis_url import redis_url

logger = logging.getLogger("Reportek")

KEY_PREFIX = "reportek:regcache:v1"
FORMAT = b"1"
SIGNATURE_SIZE = hashlib.sha256().digest_size
# seconds to connect to Valkey and to wait for it
TIMEOUT = 0.1
# errors in a row that leave Valkey alone, and for how many seconds
BREAKER_ERRORS = 3
BREAKER_SECONDS = 15
# the pod that asks the registry holds this lock, the others wait for the
# answer instead of asking too (seconds). A Valkey that answers slowly but
# within TIMEOUT is not an error: a lookup can wait for it a second at most,
# a DNS that does not answer is not bounded by TIMEOUT.
LOCK_SECONDS = 10
WAIT_SECONDS = 0.5
WAIT_STEP = 0.05
# what the page of the engine reads from Valkey: the rounds of the scan, and the
# entries whose size it asks
SCAN_ROUNDS = 100
SCAN_SECONDS = 2
SIZED_ENTRIES = 500

RELEASE_LOCK = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) else return 0 end"
)

MISS = object()
# Valkey did not answer
ERROR = object()


def human_size(size):
    """Bytes as the page shows them; None is a dash."""
    if size is None:
        return "-"
    size = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return "%d B" % size if unit == "B" else "%.1f %s" % (size, unit)
        size /= 1024


def _enabled_in_env():
    return os.environ.get("REGISTRY_SHARED_CACHE", "").lower() in ("1", "true", "yes")


def _count_keys(keys, found, sample):
    """Add the cache keys to the counts by kind and to the sample to size;
    return how many of them are locks."""
    locks = 0
    for key in keys:
        key = key.decode() if isinstance(key, bytes) else key
        parts = key[len(KEY_PREFIX) + 1 :].split(":")
        if parts[-1] == "lock":
            locks += 1
            continue
        found[parts[0]] = found.get(parts[0], 0) + 1
        if len(sample) < SIZED_ENTRIES:
            sample.append((parts[0], key))
    return locks


class SharedCache:
    """Gets what the registry answered from Valkey, or asks the registry."""

    def __init__(self, client=None):
        # a client given by the caller, in tests
        self._given = client
        self._client = None
        self._client_url = None
        self._lock = threading.Lock()
        self._errors = 0
        self._left_alone_until = 0
        # an object with record(name, outcome, seconds), see LookupStats
        self.stats = None

    # -- settings

    def enabled(self):
        if not self._secret():
            return False
        return self._given is not None or (_enabled_in_env() and bool(self._url()))

    def _url(self):
        # REGISTRY_CACHE_URL as is (it carries its own password, if any);
        # REDIS_URL with REDIS_PASSWORD, like the sessions
        return os.environ.get("REGISTRY_CACHE_URL") or redis_url()

    def _secret(self):
        secret = os.environ.get("SESSION_SECRET")
        if not secret:
            return None
        return hmac.new(
            secret.encode(), b"reportek-registry-cache-v1", hashlib.sha256
        ).digest()

    def _valkey(self):
        if self._given is not None:
            return self._given
        url = self._url()
        with self._lock:
            if self._client is None or self._client_url != url:
                import redis

                self._client = redis.Redis.from_url(
                    url,
                    socket_connect_timeout=TIMEOUT,
                    socket_timeout=TIMEOUT,
                    retry_on_timeout=False,
                )
                self._client_url = url
            return self._client

    # -- keys and values

    def _key(self, name, parts):
        digest = hashlib.sha256(
            json.dumps(parts, sort_keys=True, default=str).encode()
        ).hexdigest()
        return "%s:%s:%s" % (KEY_PREFIX, name, digest[:40])

    def _sign(self, key, body):
        return hmac.new(
            self._secret() or b"", key.encode() + b"\n" + body, hashlib.sha256
        ).digest()

    def _pack(self, key, value, fetched_at):
        body = zlib.compress(
            json.dumps({"t": fetched_at, "v": value}, separators=(",", ":")).encode()
        )
        return FORMAT + self._sign(key, body) + body

    def _unpack(self, key, raw, max_age):
        """The value of a stored entry, MISS if it cannot be trusted."""
        if not raw or raw[:1] != FORMAT:
            return MISS
        signature, body = raw[1 : 1 + SIGNATURE_SIZE], raw[1 + SIGNATURE_SIZE :]
        if not hmac.compare_digest(signature, self._sign(key, body)):
            logger.warning("Registry cache: an entry with a wrong signature")
            return MISS
        try:
            entry = json.loads(zlib.decompress(body))
            if time() - entry["t"] > max_age:
                return MISS
            return entry["v"]
        except Exception:
            return MISS

    # -- Valkey, without ever failing the caller

    def _record(self, name, outcome):
        if self.stats is not None:
            self.stats.record(name + " (valkey)", outcome)

    def _usable(self):
        return time() >= self._left_alone_until

    def _failed(self, what, exc):
        self._errors += 1
        if self._errors >= BREAKER_ERRORS:
            if self._usable():
                logger.warning(
                    "Registry cache: Valkey is left alone for %s seconds (%s: %r)",
                    BREAKER_SECONDS,
                    what,
                    exc,
                )
            self._left_alone_until = time() + BREAKER_SECONDS
        else:
            logger.debug("Registry cache: Valkey %s failed: %r", what, exc)

    def _worked(self):
        self._errors = 0

    def _call(self, what, name, function, default=None):
        """Calls Valkey; an error or a Valkey that is left alone gives default."""
        if not self._usable():
            return default
        try:
            result = function(self._valkey())
        except Exception as e:
            self._failed(what, e)
            self._record(name, "failure")
            return default
        self._worked()
        return result

    def _get(self, name, key, max_age):
        raw = self._call("get", name, lambda c: c.get(key), default=ERROR)
        if raw is ERROR:
            return ERROR
        return self._unpack(key, raw, max_age)

    def _set(self, name, key, value, ttl, fetched_at):
        try:
            packed = self._pack(key, value, fetched_at)
        except Exception as e:
            # the registry answered: the lookup does not fail for what cannot be shared
            logger.warning("Registry cache: %s cannot be stored (%r)", name, e)
            return
        self._call("set", name, lambda c: c.set(key, packed, ex=max(1, int(ttl))))

    def _take_lock(self, name, key, token):
        """True if this pod holds the lock, False if another does, None on error."""
        taken = self._call(
            "lock",
            name,
            lambda c: bool(c.set(key + ":lock", token, nx=True, ex=LOCK_SECONDS)),
        )
        return taken

    def _release_lock(self, name, key, token):
        """Deletes the lock if it is ours: a lock that expired may be another's."""
        self._call(
            "unlock",
            name,
            lambda c: c.eval(RELEASE_LOCK, 1, key + ":lock", token),
        )

    # -- the lookup

    def fetch(self, name, parts, ttl, load):
        """The answer of the registry for parts, from Valkey if a pod has it.

        parts identify the answer, with its window. ttl is the seconds that the
        answer is kept: no more than its window. load() asks the registry and
        returns (value, stored): stored says that the registry answered and the
        value can be shared. A failure of the registry is an exception of load(),
        it is not stored and it reaches the caller.
        """
        if not self.enabled():
            return load()[0]
        key = self._key(name, parts)
        value = self._lookup(name, key, ttl)
        if value is ERROR:
            # Valkey does not work: no lock, no store, one error for this lookup
            return load()[0]
        if value is not MISS:
            return value

        token = secrets.token_hex(16)
        locked = self._take_lock(name, key, token)
        try:
            if locked is False and self._usable():
                value = self._wait_for(name, key, ttl)
                if value is not MISS:
                    return value
            # the answer is as old as the moment that the registry was asked
            asked_at = time()
            value, stored = load()
            if stored:
                self._set(name, key, value, ttl, asked_at)
            return value
        finally:
            if locked:
                self._release_lock(name, key, token)

    def _lookup(self, name, key, ttl):
        self._record(name, "lookup")
        value = self._get(name, key, ttl)
        if value is MISS:
            self._record(name, "miss")
        return value

    def has(self, name, parts, ttl):
        """Does Valkey hold the answer (a lookup of the pod would not ask the registry)?

        An error is no: the lookup then goes on as without Valkey."""
        if not self.enabled():
            return False
        value = self._get(name, self._key(name, parts), ttl)
        return value is not MISS and value is not ERROR

    def _wait_for(self, name, key, ttl):
        """Waits a moment for the pod that asks the registry."""
        deadline = time() + WAIT_SECONDS
        while time() < deadline and self._usable():
            sleep(WAIT_STEP)
            value = self._get(name, key, ttl)
            if value is not MISS and value is not ERROR:
                return value
            if value is ERROR:
                break
        return MISS

    # -- what the page of the engine shows

    def status(self):
        """The state of the cache for the page of the engine, it never fails.

        It reads Valkey for the page and leaves the count of errors alone."""
        state = {
            "enabled": self.enabled(),
            "why_not": self._why_not(),
            "address": self._address(),
            "breaker": self._breaker(),
            "reachable": None,
            "error": None,
            "entries": [],
            "locks": 0,
            "truncated": False,
            "server": {},
        }
        if not state["enabled"]:
            return state
        try:
            client = self._valkey()
            state["entries"], state["locks"], state["truncated"] = self._entries(client)
            state["server"] = self._server(client)
            state["reachable"] = True
        except Exception as e:
            state["reachable"] = False
            state["error"] = type(e).__name__
        return state

    def _why_not(self):
        if self.enabled():
            return None
        if not self._secret():
            return "SESSION_SECRET is not set"
        if not _enabled_in_env():
            return "REGISTRY_SHARED_CACHE is not set"
        return "neither REGISTRY_CACHE_URL nor REDIS_URL is set"

    def _address(self):
        """Host, port and database of Valkey: never the user or the password."""
        if self._given is not None:
            return "given by the caller"
        url = self._url()
        if not url:
            return None
        try:
            parts = urlsplit(url)
            if not parts.hostname:
                return "%s (a socket)" % (parts.scheme or "unknown")
            return "%s:%s/%s" % (
                parts.hostname,
                parts.port or 6379,
                parts.path.lstrip("/") or "0",
            )
        except ValueError:
            return None

    def _breaker(self):
        left = max(0, int(self._left_alone_until - time()))
        return {"open": left > 0, "seconds_left": left, "errors": self._errors}

    def _entries(self, client):
        """The entries of the cache by kind, with the size of the ones sampled."""
        found, locks, sample, cursor = self._scan(client)
        sizes = self._sizes(client, sample)
        entries = []
        for name in sorted(found):
            seen = sizes.get(name, [])
            entries.append(
                {
                    "name": name,
                    "count": found[name],
                    "sampled": len(seen),
                    "average": sum(seen) // len(seen) if seen else None,
                    "largest": max(seen) if seen else None,
                }
            )
        return entries, locks, bool(cursor)

    @staticmethod
    def _scan(client):
        """Count the cache keys by kind, for a few rounds or seconds at most.

        Returns the counts, the number of locks, a sample of (kind, key) to
        size, and the cursor where the scan stopped (0 when it finished).
        """
        found = {}
        locks = 0
        sample = []
        cursor = 0
        deadline = time() + SCAN_SECONDS
        for _ in range(SCAN_ROUNDS):
            cursor, keys = client.scan(cursor, match=KEY_PREFIX + ":*", count=1000)
            locks += _count_keys(keys, found, sample)
            if not cursor or time() > deadline:
                break
        return found, locks, sample, cursor

    def _sizes(self, client, sample):
        """The sizes of the sampled entries by kind: not having them is not an error."""
        sizes = {}
        if not sample:
            return sizes
        try:
            pipe = client.pipeline(transaction=False)
            for _, key in sample:
                pipe.memory_usage(key)
            for (name, _), size in zip(sample, pipe.execute()):
                if size is not None:
                    sizes.setdefault(name, []).append(size)
        except Exception as e:
            logger.debug("Registry cache: the sizes cannot be read (%r)", e)
            return {}
        return sizes

    def _server(self, client):
        memory = client.info("memory")
        stats = client.info("stats")
        return {
            "used": memory.get("used_memory"),
            "peak": memory.get("used_memory_peak"),
            "maxmemory": memory.get("maxmemory"),
            "policy": memory.get("maxmemory_policy"),
            "evicted": stats.get("evicted_keys"),
            "expired": stats.get("expired_keys"),
            "total": client.dbsize(),
        }


shared_cache = SharedCache()

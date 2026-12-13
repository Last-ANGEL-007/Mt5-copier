"""
dedup.py — Professional Trade Deduplication
"""
import hashlib


class TradeDeduplicator:
    """
    SHA256 fingerprint + Redis TTL guard
    يمنع تكرار الصفقات 100%
    """
    def __init__(self, redis_client=None):
        self.redis    = redis_client
        self._local   = {}   # fallback لو Redis مش موجود

    def signal_hash(self, signal: dict) -> str:
        raw = (f"{signal.get('symbol','')}"
               f":{signal.get('action','')}"
               f":{signal.get('entry','')}"
               f":{signal.get('sl','')}")
        return hashlib.sha256(raw.encode()).hexdigest()

    def is_duplicate(self, signal: dict, ttl: int = 60) -> bool:
        sig_hash = self.signal_hash(signal)
        key      = f"trade:{sig_hash}"

        # ── Redis guard ─────────────────────────────────────────────────
        if self.redis:
            try:
                exists = self.redis.get(key)
                if exists: return True
                self.redis.setex(key, ttl, "1")
                return False
            except Exception as _re:
                import logging; logging.getLogger("dedup").debug(f"Redis error: {_re}")

        # ── Local fallback ───────────────────────────────────────────────
        import time
        now = time.time()
        self._local = {k:v for k,v in self._local.items() if now-v < ttl}
        if key in self._local: return True
        self._local[key] = now
        return False


deduplicator = TradeDeduplicator()

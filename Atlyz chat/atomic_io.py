"""Crash-safe file writes, shared by chatbot_server.py and scraper.py.

atomic_write() dumps to a temp file in the same directory, then os.replace()s
it over the target (atomic on the same filesystem). A reader can only ever see
the old complete file or the new complete file — never a half-written one.
"""
import json
import os
import tempfile


def atomic_write(path: str, text: str, encoding: str = "utf-8"):
    dirname = os.path.dirname(path) or "."
    os.makedirs(dirname, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dirname, prefix=".tmp.", suffix=".swap")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: str, obj, **kw):
    kw.setdefault("indent", 2)
    atomic_write(path, json.dumps(obj, **kw))

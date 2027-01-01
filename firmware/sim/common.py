from __future__ import annotations
from dataclasses import dataclass, field
@dataclass
class Result:
    suite: str
    name: str
    status: str  # PASS, FAIL, WARN, PENDING, INFO
    detail: str = ""
    def as_dict(self):
        return {"suite": self.suite, "name": self.name, "status": self.status, "detail": self.detail}
class Recorder:
    """Collects checks for one suite.  WARN does not fail the run; FAIL does."""
    def __init__(self, suite):
        self.suite = suite
        self.items = []
    def add(self, name, status, detail=""):
        if status not in ("PASS", "FAIL", "WARN", "PENDING", "INFO"):
            raise ValueError("bad status: " + str(status))
        self.items.append(Result(self.suite, name, status, detail))
    def check(self, name, cond, detail=""):
        self.add(name, "PASS" if cond else "FAIL", detail)
        return bool(cond)
    def eq(self, name, got, want, extra=""):
        ok = got == want
        d = "got=%r want=%r" % (got, want)
        if extra:
            d += " " + extra
        self.add(name, "PASS" if ok else "FAIL", d)
        return ok
    def info(self, name, detail=""):
        self.add(name, "INFO", detail)
    def warn(self, name, cond, detail=""):
        self.add(name, "PASS" if cond else "WARN", detail)
        return bool(cond)
    def fail(self, name, detail=""):
        self.add(name, "FAIL", detail)
    def extend(self, other):
        self.items.extend(other.items if isinstance(other, Recorder) else other)
    @property
    def failed(self):
        return [x for x in self.items if x.status == "FAIL"]
    @property
    def passed(self):
        return [x for x in self.items if x.status == "PASS"]
    def counts(self):
        out = {}
        for x in self.items:
            out[x.status] = out.get(x.status, 0) + 1
        return out
    def summary(self):
        c = self.counts()
        return self.suite + ": " + " ".join("%s=%d" % (k, c[k]) for k in sorted(c))
def fmt_bytes(data, limit=32):
    b = bytes(data)
    if len(b) > limit:
        return b[:limit].hex(" ") + " ... (%d bytes)" % len(b)
    return b.hex(" ").upper()

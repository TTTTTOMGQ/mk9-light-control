from __future__ import annotations
import hashlib
import time
from dataclasses import dataclass, field
BASELINE_SHA256 = 'b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f'
BASELINE_LEN = 32768
APP_LEN = 28672

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()

@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ''

@dataclass
class ContractReport:
    path: str
    size: int
    sha256: str
    mtime: float
    variant: str
    app_only: bool
    checks: list = field(default_factory=list)
    diff_ranges: list = field(default_factory=list)
    changed_count: int = 0
    new_code_last_nonzero: int = -1
    baseline_sha256: str = ''

    @property
    def ok(self):
        return all((c.ok for c in self.checks))

    def add(self, name, ok, detail=''):
        self.checks.append(Check(name, bool(ok), detail))

    def failed(self):
        return [c for c in self.checks if not c.ok]

    def as_dict(self):
        return {'path': self.path, 'size': self.size, 'sha256': self.sha256, 'mtime': self.mtime, 'mtime_iso': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.mtime)), 'variant': self.variant, 'app_only': self.app_only, 'changed_bytes': self.changed_count, 'diff_ranges': [list(r) for r in self.diff_ranges], 'new_code_last_nonzero': self.new_code_last_nonzero, 'baseline_sha256': self.baseline_sha256, 'checks': [{'name': c.name, 'ok': c.ok, 'detail': c.detail} for c in self.checks], 'ok': self.ok}

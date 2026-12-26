"""Where a backend config physically points, so two backends that reach the
same objects can be told apart from two that don't. Aliases a config can't
reveal (two host names for one NAS) are caught by probing at run time."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from app.config import Settings
from app.storage.config import LocalConfig, SmbConfig, StorageConfig


@dataclass(frozen=True)
class Location:
    namespace: tuple[str, ...]
    parts: tuple[str, ...]
    fold: bool = False  # path compares case-insensitively

    def _cmp(self) -> tuple[str, ...]:
        return tuple(p.casefold() for p in self.parts) if self.fold else self.parts

    def same(self, other: Location) -> bool:
        return self.namespace == other.namespace and self._cmp() == other._cmp()

    def overlaps(self, other: Location) -> bool:
        """Same place, or one inside the other."""
        a, b = self._cmp(), other._cmp()
        n = min(len(a), len(b))
        return self.namespace == other.namespace and a[:n] == b[:n]

    def prefix_to(self, inner: Location) -> str | None:
        """The key prefix (``"a/b/"``) under which ``inner`` sits strictly
        inside this location, else ``None``."""
        if self.same(inner) or not self.overlaps(inner) or len(inner.parts) < len(self.parts):
            return None
        return "/".join(inner.parts[len(self.parts) :]) + "/"


def _split(path: str) -> tuple[str, ...]:
    return tuple(p for p in path.split("/") if p not in ("", "."))


def location_of(settings: Settings, config: StorageConfig) -> Location:
    if isinstance(config, LocalConfig):
        root = Path(config.root or settings.library_root).resolve()
        return Location(("local",), root.parts)
    if isinstance(config, SmbConfig):
        host = config.host.strip().rstrip(".").casefold()
        return Location(
            ("smb", host, str(config.port), config.share.strip("/").casefold()),
            _split(config.root),
            fold=True,
        )
    endpoint = "aws"
    if config.endpoint_url:
        url = urlsplit(config.endpoint_url.strip())
        try:
            port = url.port or (443 if url.scheme == "https" else 80)
        except ValueError:
            port = url.netloc  # an unusable row saved earlier; still comparable
        endpoint = f"{(url.hostname or '').rstrip('.')}:{port}{url.path.rstrip('/')}"
    return Location(("s3", endpoint, config.bucket), _split(config.prefix))

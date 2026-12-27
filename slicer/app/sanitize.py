"""Removes script and print-host settings embedded in an uploaded model before
OrcaSlicer reads it. Only a temporary/session copy is rewritten.

Two identical copies exist, one per package: slicer/app/sanitize.py and
backend/app/pipeline/sanitize3mf.py (a test compares them). Stdlib only.

A 3MF is always repacked, so OrcaSlicer sees exactly the entry names and settings
checked here (no local/central header or unicode-name disagreements). Entries
without an unsafe key keep their content; model data is copied still compressed."""

from __future__ import annotations

import json
import re
import struct
import warnings
import zipfile
import zlib
from pathlib import Path
from xml.parsers import expat

# Keys that make OrcaSlicer run external commands or contact hosts:
# `post_process` executes arbitrary scripts on the exported G-code.
UNSAFE_KEYS = frozenset(
    {
        "post_process",
        "print_host",
        "print_host_webui",
        "printhost_apikey",
        "printhost_authorization_type",
        "printhost_cafile",
        "printhost_password",
        "printhost_port",
        "printhost_ssl_ignore_revoke",
        "printhost_user",
        "host_type",
        "bbl_use_printhost",
        "printer_agent",
    }
)
# Removed too, but every saved project may carry a value for these and they do
# nothing without a host, so the user isn't told.
QUIET_KEYS = frozenset(
    {
        "host_type",
        "bbl_use_printhost",
        "printer_agent",
        "printhost_authorization_type",
        "printhost_port",
        "printhost_ssl_ignore_revoke",
    }
)

MAX_UNZIPPED = 4 * 1024 * 1024 * 1024
MAX_SETTINGS = 32 * 1024 * 1024
MAX_ENTRIES = 50_000
_CHUNK = 1 << 20
_PRESETS = tuple(
    f"metadata/{p}_"
    for p in ("print_setting", "process_settings", "filament_settings", "machine_settings")
)
_UTF8_FLAG = 0x800
_UNICODE_PATH_EXTRA = 0x7075


class UnsafeModel(ValueError):
    """The file can't be checked, so it must not reach OrcaSlicer."""


def sanitize_model(path: Path) -> list[str]:
    """Strips `path` in place; returns the sorted names of the keys removed.
    Raises UnsafeModel for a file that can't be checked."""
    suffix = path.suffix.lower()
    if suffix not in (".3mf", ".amf"):
        return []
    removed: set[str] = set()
    try:
        if zipfile.is_zipfile(path):
            _repack(path, removed)
        elif suffix == ".3mf":
            raise UnsafeModel("the 3MF file is not a valid zip archive")
        else:
            _strip_xml(path, removed)
    except UnsafeModel:
        raise
    except (
        zipfile.BadZipFile,
        zlib.error,
        struct.error,
        expat.ExpatError,
        EOFError,
        NotImplementedError,
        OverflowError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise UnsafeModel(f"the model file is damaged or unsupported: {exc}") from None
    return sorted(removed)


def _is_settings(*names: str) -> bool:
    for name in names:
        n = name.replace("\\", "/").lower().lstrip("./")
        if n.endswith(".config") or n.startswith(_PRESETS) or "layer_config_ranges" in n:
            return True
    return False


class _Info(zipfile.ZipInfo):
    """Writes the entry name's original bytes (zipfile would re-encode cp437 names)."""

    raw_name: bytes
    utf8_flag: int

    def _encodeFilenameFlags(self):  # zipfile resets flag_bits before writing
        return self.raw_name, self.flag_bits | self.utf8_flag


def _unicode_extra(extra: bytes) -> bytes:
    i = 0
    while i + 4 <= len(extra):
        kind = int.from_bytes(extra[i : i + 2], "little")
        end = i + 4 + int.from_bytes(extra[i + 2 : i + 4], "little")
        if kind == _UNICODE_PATH_EXTRA:
            return extra[i:end]
        i = end
    return b""


def _copy_info(src: zipfile.ZipInfo, settings: bool) -> _Info:
    name = src.orig_filename.split("\0")[0]
    utf8 = src.flag_bits & _UTF8_FLAG
    info = _Info(name, date_time=src.date_time)
    info.raw_name = name.encode("utf-8" if utf8 else "cp437")
    info.utf8_flag = utf8
    info.external_attr = src.external_attr
    info.compress_type = (
        zipfile.ZIP_STORED if src.compress_type == zipfile.ZIP_STORED else zipfile.ZIP_DEFLATED
    )  # for rewritten entries; raw copies keep their own
    info._compresslevel = 1
    info.extra = b"" if settings else _unicode_extra(src.extra)
    return info


def _repack(path: Path, removed: set[str]) -> None:
    out = path.with_name(path.name + ".clean")
    scratch = path.with_name(path.name + ".entry")
    try:
        with (
            path.open("rb") as raw,
            zipfile.ZipFile(path) as zin,
            zipfile.ZipFile(out, "w") as zout,
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("ignore", UserWarning)  # duplicate names are kept, each checked
            infos = zin.infolist()
            if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNZIPPED:
                raise UnsafeModel("the model file unpacks to more than is accepted")
            if sum(i.compress_size for i in infos) > path.stat().st_size:
                raise UnsafeModel("the model file has overlapping entries")
            for src in infos:
                if src.flag_bits & 0x1:
                    raise UnsafeModel("the model file is encrypted")
                settings = _is_settings(src.orig_filename, src.filename)
                info = _copy_info(src, settings)
                if settings:
                    if src.file_size > MAX_SETTINGS:
                        raise UnsafeModel("a settings file inside the model is too large")
                    with zin.open(src) as fh:
                        data = fh.read()
                    zout.writestr(info, _strip_settings(data, scratch, removed), compresslevel=1)
                elif path.suffix.lower() == ".amf" and src.filename.lower().endswith(".amf"):
                    with zin.open(src) as fh, scratch.open("wb") as tmp:
                        while chunk := fh.read(_CHUNK):
                            tmp.write(chunk)
                    _strip_xml(scratch, removed)
                    info.file_size = scratch.stat().st_size
                    with scratch.open("rb") as fh, zout.open(info, "w") as dst:
                        while chunk := fh.read(_CHUNK):
                            dst.write(chunk)
                else:
                    _copy_raw(raw, zout, src, info)
        out.replace(path)
    finally:
        scratch.unlink(missing_ok=True)
        out.unlink(missing_ok=True)


def _copy_raw(raw, zout: zipfile.ZipFile, src: zipfile.ZipInfo, info: _Info) -> None:
    """Appends `src`'s data to `zout` as stored in the archive: no inflate/deflate,
    so a large model costs a file copy. zipfile has no public call for this."""
    raw.seek(src.header_offset)
    head = raw.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise zipfile.BadZipFile("bad local header")
    name_len, extra_len = struct.unpack("<HH", head[26:30])
    raw.seek(name_len + extra_len, 1)
    info.compress_type = src.compress_type
    info.CRC, info.compress_size, info.file_size = src.CRC, src.compress_size, src.file_size
    info.header_offset = zout.fp.tell()
    zout.fp.write(info.FileHeader())
    left = src.compress_size
    while left:
        chunk = raw.read(min(_CHUNK, left))
        if not chunk:
            raise zipfile.BadZipFile("truncated entry")
        zout.fp.write(chunk)
        left -= len(chunk)
    zout.filelist.append(info)
    zout.NameToInfo[info.filename] = info
    zout.start_dir = zout.fp.tell()
    zout._didModify = True


def _strip_settings(data: bytes, scratch: Path, removed: set[str]) -> bytes:
    """One settings entry: JSON, XML, or `key = value` lines (Slic3r_PE.config, ini)."""
    head = data.removeprefix(b"\xef\xbb\xbf").lstrip()[:2]
    if head.startswith(b"{"):
        try:
            cfg = json.loads(data)
        except ValueError:
            raise UnsafeModel("a settings file inside the model is not valid JSON") from None
        bad = [
            k for k, v in cfg.items() if k.lower() in UNSAFE_KEYS and v not in ("", [], [""], None)
        ]
        if not bad:
            return data
        for key in bad:
            del cfg[key]
            removed.add(key.lower())
        return json.dumps(cfg, indent=4 if b"\n" in data.strip() else None).encode()
    if head.startswith((b"<", b"\xff\xfe", b"\xfe\xff")) or b"\0" in head:
        scratch.write_bytes(data)
        _strip_xml(scratch, removed)
        return scratch.read_bytes()
    kept = []
    for line in data.splitlines(keepends=True):
        key, sep, value = line.partition(b"=")
        words = re.findall(rb"\w+", key) if sep else []
        name = words[-1].decode().lower() if words else ""
        if name in UNSAFE_KEYS and value.strip() not in (b"", b'""'):
            removed.add(name)
        else:
            kept.append(line)
    return b"".join(kept)


def _unsafe_attr(attrs: dict) -> str | None:
    for attr in ("key", "opt_key", "type"):
        name = attrs.get(attr, "").lower().removeprefix("slic3r.")
        if name in UNSAFE_KEYS:
            return name
    return None


def _strip_xml(path: Path, removed: set[str]) -> None:
    """Cuts every element that sets an unsafe key out of the XML at `path`,
    leaving all other bytes as they were. Streams both passes."""
    parser = expat.ParserCreate()
    cuts: list[tuple[int, int]] = []
    depth = 0
    start: tuple[int, int] | None = None  # (byte offset, depth) of the element being cut
    closed = False  # that element has ended; the next event marks where

    def mark(*_args) -> None:
        nonlocal start, closed
        if closed:
            cuts.append((start[0], parser.CurrentByteIndex))
            start, closed = None, False

    def opened(_tag, attrs) -> None:
        nonlocal depth, start
        mark()
        depth += 1
        if start is None and (name := _unsafe_attr(attrs)):
            removed.add(name)
            start = (parser.CurrentByteIndex, depth)

    def ended(_tag) -> None:
        nonlocal depth, closed
        mark()
        if start is not None and start[1] == depth:
            closed = True
        depth -= 1

    def doctype(*_args) -> None:
        raise UnsafeModel("XML with a DOCTYPE is not accepted")

    parser.StartElementHandler = opened
    parser.EndElementHandler = ended
    parser.StartDoctypeDeclHandler = doctype
    parser.CharacterDataHandler = mark
    parser.CommentHandler = mark
    parser.ProcessingInstructionHandler = mark
    parser.StartCdataSectionHandler = mark
    parser.DefaultHandlerExpand = mark
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            parser.Parse(chunk, False)
        parser.Parse(b"", True)
    if closed:  # the cut element was the last thing in the file
        cuts.append((start[0], path.stat().st_size))
    if not cuts:
        return
    out = path.with_name(path.name + ".xml")
    with path.open("rb") as src, out.open("wb") as dst:
        pos = 0
        for begin, end in cuts:
            while pos < begin:
                chunk = src.read(min(_CHUNK, begin - pos))
                dst.write(chunk)
                pos += len(chunk)
            src.seek(end)
            pos = end
        while chunk := src.read(_CHUNK):
            dst.write(chunk)
    out.replace(path)

"""A persistent key-value store built on an append-only log.

Every write appends a record to a file. An in-memory index maps each live key to
the offset of its newest record, so a read is one hash lookup plus one pread.
Compaction rewrites the file with only the live records.

Record layout on disk, all little-endian:

    crc        uint32   zlib.crc32 of everything after this field
    key_len    uint32
    value_len  uint32
    tombstone  uint8    1 = delete marker, 0 = value
    key        key_len bytes
    value      value_len bytes
"""

from __future__ import annotations

import os
import struct
import zlib
from dataclasses import dataclass, field

_HEADER = struct.Struct("<IIIB")  # crc, key_len, value_len, tombstone
HEADER_SIZE = _HEADER.size  # 13 bytes

MAX_KEY_LENGTH = 1 << 20  # 1 MiB
MAX_VALUE_LENGTH = 1 << 28  # 256 MiB


@dataclass
class Stats:
    """A snapshot of the store's counters."""

    live_keys: int = 0
    records: int = 0  # records appended by this instance
    replayed_records: int = 0  # records read back from disk on open
    file_bytes: int = 0
    live_bytes: int = 0  # bytes compaction would keep
    recovered_truncations: int = 0  # damaged tail records dropped on open


@dataclass
class _Location:
    offset: int
    key_length: int
    value_length: int


def _write_all(fd: int, data: bytes, offset: int) -> None:
    written = 0
    while written < len(data):
        written += os.pwrite(fd, data[written:], offset + written)


def _encode_record(tombstone: int, key: bytes, value: bytes) -> bytes:
    body = _HEADER.pack(0, len(key), len(value), tombstone)[4:] + key + value
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return _HEADER.pack(crc, len(key), len(value), tombstone) + key + value


class KVStore:
    """An append-only log with an in-memory index, like a small Bitcask.

    Keys and values are ``bytes`` so that anything can be stored, including data
    with zero bytes in it.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.fspath(path)
        self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        self._end_offset = 0
        self._index: dict[bytes, _Location] = {}
        self._stats = Stats()
        self._replay()

    # ------------------------------------------------------------- lifecycle

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def __enter__(self) -> "KVStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except OSError:
            pass

    # ------------------------------------------------------------------ write

    def set(self, key: bytes, value: bytes) -> None:
        """Store a value, overwriting any previous one."""
        offset = self._end_offset
        self._append_record(0, key, value)
        self._index[key] = _Location(offset, len(key), len(value))

    def delete(self, key: bytes) -> bool:
        """Remove a key. Returns False when it was not there."""
        if key not in self._index:
            return False
        self._append_record(1, key, b"")
        del self._index[key]
        return True

    def sync(self) -> None:
        """Flush the file to disk (fsync). Writes otherwise sit in the page cache."""
        os.fsync(self._fd)

    def compact(self) -> None:
        """Rewrite the file with only the live records, dropping dead ones."""
        temporary_path = self.path + ".compact"
        temporary_fd = os.open(temporary_path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            offset = 0
            for key, location in self._index.items():
                record = _encode_record(0, key, self._read_value(location))
                _write_all(temporary_fd, record, offset)
                offset += len(record)
            os.fsync(temporary_fd)
        except BaseException:
            os.close(temporary_fd)
            os.unlink(temporary_path)
            raise
        os.close(temporary_fd)

        # rename is atomic, so a crash here leaves either the old file or the
        # new one, never a half-written mix.
        os.replace(temporary_path, self.path)

        new_fd = os.open(self.path, os.O_RDWR)
        os.close(self._fd)
        self._fd = new_fd
        self._stats.replayed_records = 0
        self._replay()

    # ------------------------------------------------------------------- read

    def get(self, key: bytes) -> bytes | None:
        location = self._index.get(key)
        if location is None:
            return None
        return self._read_value(location)

    def __contains__(self, key: object) -> bool:
        return key in self._index

    def __len__(self) -> int:
        return len(self._index)

    def keys(self) -> list[bytes]:
        return list(self._index)

    def stats(self) -> Stats:
        result = Stats(
            live_keys=len(self._index),
            records=self._stats.records,
            replayed_records=self._stats.replayed_records,
            file_bytes=os.fstat(self._fd).st_size,
            live_bytes=sum(len(key) + location.value_length for key, location in self._index.items()),
            recovered_truncations=self._stats.recovered_truncations,
        )
        return result

    # -------------------------------------------------------------- internals

    def _read_value(self, location: _Location) -> bytes:
        value_offset = location.offset + HEADER_SIZE + location.key_length
        if location.value_length == 0:
            return b""
        value = os.pread(self._fd, location.value_length, value_offset)
        if len(value) != location.value_length:
            raise OSError("kv: value bytes are missing from the log")
        return value

    def _append_record(self, tombstone: int, key: bytes, value: bytes) -> None:
        if not key:
            raise ValueError("keys cannot be empty")
        if len(key) > MAX_KEY_LENGTH:
            raise ValueError("key is too long")
        if len(value) > MAX_VALUE_LENGTH:
            raise ValueError("value is too long")

        record = _encode_record(tombstone, key, value)
        start = self._end_offset
        try:
            _write_all(self._fd, record, start)
        except OSError:
            # Leave the file at the last complete record so the next open does
            # not have to trim a half-written one.
            os.ftruncate(self._fd, start)
            raise
        self._end_offset = start + len(record)
        self._stats.records += 1

    def _replay(self) -> None:
        """Rebuild the index from the log, dropping a damaged tail."""
        self._index.clear()
        file_size = os.fstat(self._fd).st_size
        offset = 0

        while offset + HEADER_SIZE <= file_size:
            header = os.pread(self._fd, HEADER_SIZE, offset)
            if len(header) < HEADER_SIZE:
                break

            crc, key_length, value_length, tombstone = _HEADER.unpack(header)
            if key_length == 0 or key_length > MAX_KEY_LENGTH or value_length > MAX_VALUE_LENGTH:
                break  # nonsense lengths mean the header is corrupt

            record_size = HEADER_SIZE + key_length + value_length
            if offset + record_size > file_size:
                break  # the write of this record never finished

            record = os.pread(self._fd, record_size, offset)
            if len(record) < record_size:
                break
            if zlib.crc32(record[4:]) & 0xFFFFFFFF != crc:
                break  # the record was torn or corrupted

            key = record[HEADER_SIZE : HEADER_SIZE + key_length]
            if tombstone:
                self._index.pop(key, None)
            else:
                self._index[key] = _Location(offset, key_length, value_length)
            self._stats.replayed_records += 1
            offset += record_size

        if offset < file_size:
            # A crash in the middle of a write leaves a partial record. Dropping
            # it keeps the log readable instead of failing every future open.
            os.ftruncate(self._fd, offset)
            self._stats.recovered_truncations += 1

        self._end_offset = offset

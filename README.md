# Key-Value Store in Python

A small persistent key-value store built on an append-only log, in the spirit of
Bitcask. `set`, `get` and `delete` work on an in-memory index while every write is
appended to a file, so data survives a restart and a crash only costs the last
half-written record. Python 3.10+, standard library only.

## The problem

An in-memory dict is fast but loses everything when the process exits. Writing
the whole dict to disk on every change is far too slow. The middle ground used
by Bitcask, LevelDB's log and most write-ahead logs: append each change to a
file, keep an index in memory that points into that file, and periodically
rewrite the file to drop dead records.

## Design

**On disk.** The file is a sequence of records, all little-endian:

```
+--------+---------+-----------+-----------+-----+-------+
|  crc   | key_len | value_len | tombstone | key | value |
| 4 B    | 4 B     | 4 B       | 1 B       | ... | ...   |
+--------+---------+-----------+-----------+-----+-------+
```

- `crc` is `zlib.crc32` of every field after it. It catches a record torn by a
  crash or a bit flip on disk.
- `tombstone` is 0 for a value and 1 for a delete marker. Deletes are appended
  like writes, so they are as durable as writes and never require rewriting the
  file.

**In memory.** A `dict[bytes, _Location]` maps each live key to the offset of its
newest record plus the key and value lengths. `get` is one dict lookup plus one
`os.pread` of exactly the value bytes.

**Opening the file.** `_replay()` reads records from offset 0, checking each
checksum, and rebuilds the index. If the last record is incomplete or fails its
checksum, the file is truncated at that point and every earlier record is kept.
This is what makes the store survive a crash in the middle of a write.

**Compaction.** `compact()` writes only the live records to a temporary file,
fsyncs it, and `os.replace`s it over the original (atomic), then reopens and
replays. Overwritten values and delete markers disappear, so the file shrinks
back to roughly the size of the live data.

## Complexity

| Operation | Cost |
| --- | --- |
| `set` / `delete` | O(1) dict work + one append of key+value |
| `get` | O(1) dict lookup + one `pread` of the value |
| open / replay | O(size of the log file) |
| `compact` | O(size of the live data) |

Space on disk is O(live data + dead records); dead records are reclaimed by
compaction. Memory is O(number of live keys) for the index.

Durability: writes reach the OS immediately, and `sync()` calls `fsync` when the
caller needs the data on the physical disk.

## Usage

```bash
python3 -m kvstore <file> set <key> <value>
python3 -m kvstore <file> get <key>
python3 -m kvstore <file> del <key>
python3 -m kvstore <file> list
python3 -m kvstore <file> compact
python3 -m kvstore <file> stats
```

As a library:

```python
from kvstore import KVStore

with KVStore("data.log") as store:
    store.set(b"name", b"Mohamed")
    print(store.get(b"name"))   # b'Mohamed'
    store.delete(b"name")
    store.compact()
```

Keys and values are `bytes`, so binary data and values containing zero bytes
work as well as text.

## Tests

```bash
make check      # python3 -m unittest discover -s tests -t . -v
```

`tests/test_store.py` covers:

- set / get / delete / `in`, and deleting a missing key
- overwriting a key and reading back the newest value
- data surviving a close and reopen
- keys and values containing zero bytes, an empty value, and a 1 MiB value
- rejecting an empty key
- listing keys
- a truncated tail (simulating a crash mid-write) being dropped on open while
  every complete record survives, and the store staying writable afterwards
- a corrupted record (one flipped byte) stopping replay at that record, with
  earlier records intact
- compaction keeping all live values, shrinking the file, surviving a reopen,
  and working on an empty store
- statistics (record counts, file size, live bytes)

```
$ make check
Ran 14 tests in 0.010s

OK
```

## Limits and possible next steps

- One process at a time; there is no file lock yet, so two writers would corrupt
  the log.
- The whole index lives in memory, so the key set has to fit in RAM.
- No background compaction: `compact()` blocks and rewrites everything at once.
  A real store would compact incrementally and keep old files for readers.
- Values are read into memory whole; large values would want a streaming API.

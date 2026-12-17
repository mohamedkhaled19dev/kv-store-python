"""Command line entry point.

    python3 -m kvstore <file> set <key> <value>
    python3 -m kvstore <file> get <key>
    python3 -m kvstore <file> del <key>
    python3 -m kvstore <file> list
    python3 -m kvstore <file> compact
    python3 -m kvstore <file> stats
"""

from __future__ import annotations

import argparse
import sys

from .store import KVStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kvstore", description="A log-structured key-value store.")
    parser.add_argument("file", help="path to the log file")
    parser.add_argument(
        "command", choices=["set", "get", "del", "list", "compact", "stats"], help="what to do"
    )
    parser.add_argument("key", nargs="?", help="key for set/get/del")
    parser.add_argument("value", nargs="?", help="value for set")
    arguments = parser.parse_args(argv)

    if arguments.command == "set" and (arguments.key is None or arguments.value is None):
        parser.error("set needs a key and a value")
    if arguments.command in {"get", "del"} and arguments.key is None:
        parser.error(f"{arguments.command} needs a key")

    with KVStore(arguments.file) as store:
        if arguments.command == "set":
            key = arguments.key.encode()
            store.set(key, arguments.value.encode())
            store.sync()
            print(f"stored {arguments.key} ({len(arguments.value.encode())} bytes)")
            return 0

        if arguments.command == "get":
            value = store.get(arguments.key.encode())
            if value is None:
                print(f"key not found: {arguments.key}", file=sys.stderr)
                return 1
            print(value.decode(errors="replace"))
            return 0

        if arguments.command == "del":
            if not store.delete(arguments.key.encode()):
                print(f"key not found: {arguments.key}", file=sys.stderr)
                return 1
            store.sync()
            print(f"deleted {arguments.key}")
            return 0

        if arguments.command == "list":
            for key in sorted(store.keys()):
                value = store.get(key) or b""
                print(f"{key.decode(errors='replace')} = {value.decode(errors='replace')}")
            return 0

        if arguments.command == "compact":
            before = store.stats()
            store.compact()
            after = store.stats()
            print(
                f"compacted: {before.file_bytes} bytes -> {after.file_bytes} bytes, "
                f"{after.live_keys} live keys"
            )
            return 0

        stats = store.stats()
        print(f"live keys:         {stats.live_keys}")
        print(f"records written:   {stats.records}")
        print(f"records replayed:  {stats.replayed_records}")
        print(f"file bytes:        {stats.file_bytes}")
        print(f"live bytes:        {stats.live_bytes}")
        print(f"truncated on open: {stats.recovered_truncations}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

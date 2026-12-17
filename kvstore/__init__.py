"""A small persistent key-value store built on an append-only log."""

from .store import KVStore, Stats

__all__ = ["KVStore", "Stats"]

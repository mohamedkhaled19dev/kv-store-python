import os
import tempfile
import unittest

from kvstore import KVStore


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "test.log")


class BasicsTests(StoreTestCase):
    def test_set_and_get(self):
        with KVStore(self.path) as store:
            store.set(b"name", b"Mohamed")
            store.set(b"city", b"Giza")

            self.assertEqual(len(store), 2)
            self.assertEqual(store.get(b"name"), b"Mohamed")
            self.assertEqual(store.get(b"city"), b"Giza")
            self.assertIsNone(store.get(b"missing"))
            self.assertIn(b"name", store)
            self.assertNotIn(b"missing", store)

    def test_overwrite_returns_newest_value(self):
        with KVStore(self.path) as store:
            store.set(b"counter", b"1")
            store.set(b"counter", b"2")
            store.set(b"counter", b"3")

            self.assertEqual(len(store), 1)
            self.assertEqual(store.get(b"counter"), b"3")
            self.assertEqual(store.stats().records, 3)

    def test_delete(self):
        with KVStore(self.path) as store:
            store.set(b"a", b"1")
            store.set(b"b", b"2")

            self.assertTrue(store.delete(b"a"))
            self.assertFalse(store.delete(b"a"))
            self.assertEqual(len(store), 1)
            self.assertNotIn(b"a", store)
            self.assertEqual(store.get(b"b"), b"2")

    def test_empty_key_is_rejected(self):
        with KVStore(self.path) as store:
            with self.assertRaises(ValueError):
                store.set(b"", b"value")
            self.assertEqual(len(store), 0)

    def test_keys(self):
        with KVStore(self.path) as store:
            store.set(b"c", b"3")
            store.set(b"a", b"1")
            store.set(b"b", b"2")
            store.delete(b"b")
            self.assertEqual(sorted(store.keys()), [b"a", b"c"])


class PersistenceTests(StoreTestCase):
    def test_data_survives_reopen(self):
        with KVStore(self.path) as store:
            store.set(b"first", b"one")
            store.set(b"second", b"two")
            store.delete(b"first")
            store.set(b"third", b"three")
            store.sync()

        with KVStore(self.path) as store:
            self.assertEqual(len(store), 2)
            self.assertNotIn(b"first", store)
            self.assertEqual(store.get(b"second"), b"two")
            self.assertEqual(store.get(b"third"), b"three")
            self.assertEqual(store.stats().replayed_records, 4)

    def test_binary_keys_and_values(self):
        key = b"bin\x00key"
        value = b"val\x00ue\xff\x01"
        with KVStore(self.path) as store:
            store.set(key, value)
            self.assertEqual(store.get(key), value)

        with KVStore(self.path) as store:
            self.assertEqual(store.get(key), value)

    def test_empty_and_large_values(self):
        large = b"x" * (1024 * 1024)
        with KVStore(self.path) as store:
            store.set(b"empty", b"")
            store.set(b"large", large)
            self.assertEqual(store.get(b"empty"), b"")
            self.assertEqual(store.get(b"large"), large)

        with KVStore(self.path) as store:
            self.assertEqual(store.get(b"large"), large)

    def test_delete_survives_reopen(self):
        with KVStore(self.path) as store:
            store.set(b"gone", b"value")
            store.delete(b"gone")

        with KVStore(self.path) as store:
            self.assertEqual(len(store), 0)
            self.assertNotIn(b"gone", store)
            store.set(b"gone", b"again")
            self.assertEqual(store.get(b"gone"), b"again")


class RecoveryTests(StoreTestCase):
    def test_truncated_tail_is_dropped_on_open(self):
        with KVStore(self.path) as store:
            store.set(b"k0", b"v0")
            store.set(b"k1", b"v1")
            store.set(b"k2", b"v2")

        full_size = os.path.getsize(self.path)
        with open(self.path, "ab") as log:
            log.write(b"abc")  # a write that never finished

        with KVStore(self.path) as store:
            self.assertEqual(len(store), 3)
            self.assertEqual(store.get(b"k2"), b"v2")
            self.assertEqual(store.stats().recovered_truncations, 1)

            store.set(b"k3", b"v3")  # the store must still be writable
            self.assertEqual(store.get(b"k3"), b"v3")

        # The partial tail is trimmed, the new record is appended after it.
        self.assertEqual(os.path.getsize(self.path), full_size + 17)

    def test_corrupt_record_stops_replay(self):
        # Each record here is 13 (header) + 2 (key) + 2 (value) = 17 bytes.
        with KVStore(self.path) as store:
            store.set(b"k0", b"v0")
            store.set(b"k1", b"v1")
            store.set(b"k2", b"v2")

        with open(self.path, "r+b") as log:
            log.seek(17 + 13 + 2)  # first value byte of the second record
            original = log.read(1)
            log.seek(17 + 13 + 2)
            log.write(bytes([original[0] ^ 0x5A]))

        with KVStore(self.path) as store:
            self.assertEqual(len(store), 1)
            self.assertEqual(store.get(b"k0"), b"v0")
            self.assertNotIn(b"k1", store)
            self.assertEqual(store.stats().recovered_truncations, 1)


class CompactionTests(StoreTestCase):
    def test_compaction_keeps_live_data_and_shrinks_file(self):
        with KVStore(self.path) as store:
            for number in range(100):
                for version in range(3):
                    store.set(f"key{number}".encode(), f"value{number}-v{version}".encode())
            for number in range(0, 100, 2):
                store.delete(f"key{number}".encode())

            before = store.stats()
            self.assertEqual(before.live_keys, 50)
            self.assertGreater(before.file_bytes, before.live_bytes)

            store.compact()

            after = store.stats()
            self.assertEqual(after.live_keys, 50)
            self.assertLess(after.file_bytes, before.file_bytes)
            self.assertGreaterEqual(after.file_bytes, after.live_bytes)
            self.assertEqual(after.recovered_truncations, 0)

            for number in range(1, 100, 2):
                self.assertEqual(store.get(f"key{number}".encode()), f"value{number}-v2".encode())
            self.assertNotIn(b"key0", store)

        with KVStore(self.path) as store:  # still readable after compaction
            self.assertEqual(len(store), 50)
            self.assertEqual(store.get(b"key99"), b"value99-v2")

    def test_compaction_on_empty_store(self):
        with KVStore(self.path) as store:
            store.set(b"only", b"value")
            store.delete(b"only")
            store.compact()
            self.assertEqual(len(store), 0)
            self.assertEqual(os.path.getsize(self.path), 0)


class StatsTests(StoreTestCase):
    def test_stats_after_writes(self):
        with KVStore(self.path) as store:
            store.set(b"a", b"12345")
            store.set(b"b", b"12345")

            stats = store.stats()
            self.assertEqual(stats.live_keys, 2)
            self.assertEqual(stats.records, 2)
            self.assertEqual(stats.replayed_records, 0)
            self.assertEqual(stats.file_bytes, 2 * (13 + 1 + 5))
            self.assertEqual(stats.live_bytes, 2 * (1 + 5))


if __name__ == "__main__":
    unittest.main()

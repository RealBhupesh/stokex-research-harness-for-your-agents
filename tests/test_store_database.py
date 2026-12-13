import pathlib
import tempfile
import unittest

from stockex.store.database import PointInTimeStore
from stockex.store.records import StoreValidationError, validate_envelope


def issuer_envelope():
    return {
        "schema_version": 1,
        "record_type": "issuer",
        "record": {
            "issuer_id": "issuer_example",
            "legal_name": "Example Limited",
            "status": "ACTIVE",
        },
    }


def security_envelope():
    return {
        "schema_version": 1,
        "record_type": "security",
        "record": {
            "security_id": "INE000A01001",
            "issuer_id": "issuer_example",
            "isin": "INE000A01001",
            "exchange": "NSE",
            "instrument_type": "EQUITY",
        },
    }


def source_envelope():
    return {
        "schema_version": 1,
        "record_type": "source",
        "record": {
            "source_id": "src_exchange_1",
            "publisher": "Example Exchange",
            "source_class": "EXCHANGE",
        },
    }


def symbol_envelope(symbol_id, valid_from, valid_to, symbol="EXAMPLE"):
    return {
        "schema_version": 1,
        "record_type": "security_symbol",
        "record": {
            "symbol_id": symbol_id,
            "security_id": "INE000A01001",
            "symbol": symbol,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "source_id": "src_exchange_1",
        },
    }


def ingest_identity_fixture(store):
    store.ingest(validate_envelope(issuer_envelope()))
    store.ingest(validate_envelope(security_envelope()))
    store.ingest(validate_envelope(source_envelope()))


class StoreDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.directory.name) / "stockex.sqlite3"
        self.store = PointInTimeStore.open(self.path)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_ingests_dependencies_and_replays_idempotently(self):
        first = self.store.ingest(validate_envelope(issuer_envelope()))
        second = self.store.ingest(validate_envelope(issuer_envelope()))
        self.assertEqual(first.status, "INSERTED")
        self.assertEqual(second.status, "UNCHANGED")

    def test_rejects_same_id_with_different_content(self):
        self.store.ingest(validate_envelope(issuer_envelope()))
        changed = issuer_envelope()
        changed["record"]["legal_name"] = "Changed Limited"
        with self.assertRaises(StoreValidationError) as caught:
            self.store.ingest(validate_envelope(changed))
        self.assertEqual(caught.exception.code, "IDEMPOTENCY_CONFLICT")

    def test_enforces_foreign_keys(self):
        with self.assertRaises(StoreValidationError) as caught:
            self.store.ingest(validate_envelope(security_envelope()))
        self.assertEqual(caught.exception.code, "ISSUER_MISSING")

    def test_rejects_overlapping_symbol_intervals(self):
        ingest_identity_fixture(self.store)
        self.store.ingest(validate_envelope(symbol_envelope("sym1", "2020-01-01T00:00:00Z", None)))
        with self.assertRaises(StoreValidationError) as caught:
            self.store.ingest(validate_envelope(symbol_envelope("sym2", "2021-01-01T00:00:00Z", None)))
        self.assertEqual(caught.exception.code, "SYMBOL_INTERVAL_OVERLAP")

    def _observation(self, observation_id, **fields):
        record = {"observation_id": observation_id, "security_id": "INE000A01001", "field": "financial.revenue",
                  "value_type": "NUMBER", "value_number": 100.0, "unit": "INR_CRORE", "source_id": "src_dated",
                  "available_at": "2026-05-20T00:00:00Z", "revision_number": 0, **fields}
        return validate_envelope({"schema_version": 1, "record_type": "observation", "record": record})

    def _dated_fixture(self):
        ingest_identity_fixture(self.store)
        self.store.ingest(validate_envelope({"schema_version": 1, "record_type": "source", "record": {
            "source_id": "src_dated", "publisher": "Company", "available_at": "2026-05-01T00:00:00Z"}}))

    def test_optional_validity_and_quality_default_so_records_are_returned(self):
        self._dated_fixture()
        self.store.ingest(self._observation("obs_minimal"))
        selected = self.store.observation_as_of("INE000A01001", "financial.revenue", "2026-06-01T00:00:00Z")
        self.assertEqual(selected["observation_id"], "obs_minimal")
        self.assertEqual((selected["valid_from"], selected["quality_status"]), ("2026-05-20T00:00:00Z", "PROVISIONAL"))
        # Re-importing the same submitted record is still idempotent.
        self.assertEqual(self.store.ingest(self._observation("obs_minimal")).status, "UNCHANGED")

    def test_revision_with_the_parent_validity_start_is_rejected(self):
        self._dated_fixture()
        self.store.ingest(self._observation("obs_parent", valid_from="2026-05-20T00:00:00Z", quality_status="VERIFIED"))
        with self.assertRaises(StoreValidationError) as caught:
            self.store.ingest(self._observation("obs_child", valid_from="2026-05-20T00:00:00Z", revision_number=1,
                                                revision_of="obs_parent", quality_status="VERIFIED",
                                                available_at="2026-05-21T00:00:00Z"))
        self.assertEqual(caught.exception.code, "REVISION_INTERVAL_INVALID")
        self.assertTrue(self.store.integrity_report()["valid"])

    def test_transaction_rolls_back_default_ingests(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.ingest(validate_envelope(issuer_envelope()))
                raise RuntimeError("force rollback")
        count = self.store.connection.execute("SELECT COUNT(*) FROM issuers").fetchone()[0]
        self.assertEqual(count, 0)

    def test_rejects_overlapping_intervals_after_ticker_change(self):
        ingest_identity_fixture(self.store)
        self.store.ingest(
            validate_envelope(symbol_envelope("sym1", "2020-01-01T00:00:00Z", "2022-01-01T00:00:00Z"))
        )
        with self.assertRaises(StoreValidationError) as caught:
            self.store.ingest(
                validate_envelope(
                    symbol_envelope("sym2", "2021-01-01T00:00:00Z", None, symbol="RENAMED")
                )
            )
        self.assertEqual(caught.exception.code, "SYMBOL_INTERVAL_OVERLAP")


if __name__ == "__main__":
    unittest.main()

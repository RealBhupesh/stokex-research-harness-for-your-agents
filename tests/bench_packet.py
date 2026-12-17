"""Compare STOCKEX packet exports or integrity reports on the same synthetic data.

Run from the patched checkout:
    python -m tests.bench_packet /path/to/baseline /path/to/patched
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

from stockex.store.database import PointInTimeStore
from stockex.store.records import validate_envelope


FIELDS = [f"synthetic.metric_{i:02d}" for i in range(12)]
SECURITY = "SYNTHETIC"
START = datetime(2025, 1, 1, tzinfo=timezone.utc)
CUTOFF = "2026-01-01T00:00:00Z"
RUNNER = """
import resource, sys
from stockex.cli import main
code = main(sys.argv[1:])
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print("peak_rss_kib=" + str(rss // 1024 if sys.platform == "darwin" else rss), file=sys.stderr)
sys.exit(code)
"""
SUBPROCESS_ENV = {**os.environ, "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1"}


def seed(path, rows_per_field, metadata_bytes):
    def record(kind, **fields):
        return validate_envelope(dict(schema_version=1, record_type=kind, record=fields))

    with PointInTimeStore.open(path) as store, store.transaction():
        store.ingest(record("issuer", issuer_id="synthetic", legal_name="Synthetic benchmark"))
        store.ingest(record("security", security_id=SECURITY, issuer_id="synthetic", exchange="NSE"))
        for source in ("synthetic-original", "synthetic-competitor"):
            store.ingest(record("source", source_id=source, publisher=source, source_class="EXCHANGE",
                                uri=f"https://example.invalid/{source}", published_at=START.isoformat(),
                                available_at=START.isoformat()))
        metadata = {"synthetic_padding": "x" * metadata_bytes}

        def add(oid, field, index, source="synthetic-original", quality="VERIFIED"):
            stamp = (START + timedelta(minutes=index)).isoformat()
            store.ingest(record("observation", observation_id=oid, security_id=SECURITY, field=field,
                                source_id=source, value_type="NUMBER", revision_number=0,
                                value_number=index + (source == "synthetic-competitor"),
                                unit="synthetic-units", available_at=stamp, quality_status=quality,
                                metadata=metadata))

        for field in FIELDS:
            for index in range(rows_per_field):
                add(f"{field}.{index:07d}", field, index)
        add("competing-source", FIELDS[0], rows_per_field - 1, "synthetic-competitor")
        add("quarantined-source", FIELDS[0], rows_per_field + 1, quality="QUARANTINED")


def run(checkout, database, operation):
    cmd = [sys.executable, "-c", RUNNER, operation, str(database)]
    if operation == "packet":
        cmd.extend([SECURITY, "--cutoff", CUTOFF, "--fields", *FIELDS, "synthetic.missing"])
    start = time.perf_counter()
    proc = subprocess.run(cmd, cwd=checkout, check=True, capture_output=True, text=True, env=SUBPROCESS_ENV)
    elapsed = time.perf_counter() - start
    rss_kib = int(proc.stderr.strip().removeprefix("peak_rss_kib="))
    payload = json.loads(proc.stdout)
    if operation == "packet":
        del payload["generated_at"]  # Wall-clock field is intentionally nondeterministic.
        assert len(payload["observations"]) == len(FIELDS)
        assert payload["gaps"] == ["synthetic.missing"]
        assert [row["observation_id"] for row in payload["conflicts"][0]["observations"]][0] == "competing-source"
        assert payload["integrity"]["quarantined_records_excluded"] == 1
        output_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    else:
        assert payload["valid"] is False
        assert [error["code"] for error in payload["errors"]] == ["EQUAL_TIME_CONFLICT"]
        assert payload["errors"][0]["observation_ids"][0] == "competing-source"
        assert payload["warnings"] == []
        output_bytes = proc.stdout.encode()
    digest = hashlib.sha256(output_bytes).hexdigest()
    return elapsed, rss_kib, digest


def verify_research(checkouts, database):
    source = database.with_name("research-input.json")
    source.write_text(json.dumps({
        "evidence": {"database": str(database), "security_id": SECURITY, "cutoff": CUTOFF,
                     "fields": [*FIELDS, "synthetic.missing"],
                     "metadata": {"issuer": "Synthetic benchmark", "symbol": SECURITY, "exchange": "NSE"},
                     "mandate": {"mode": "LONG_TERM_COMPOUNDING", "horizon": "5 years",
                                 "personalized_sizing": False}},
        "reports": [], "skeptical_review": {},
    }))
    bundles = []
    for index, checkout in enumerate(checkouts):
        cmd = [sys.executable, "-m", "stockex.cli"]
        bundle = database.with_name(f"bundle-{index}")
        synth = subprocess.run([*cmd, "research-synthesize", str(source), "--out", str(bundle)], cwd=checkout,
                               capture_output=True, env=SUBPROCESS_ENV)
        assert synth.returncode == 3, (synth.stdout, synth.stderr)
        result = json.loads(synth.stdout)
        assert result["status"] == "BLOCKED"
        assert "UNRESOLVED_CONTROLLING_EVIDENCE" in {item["code"] for item in result["errors"]}
        subprocess.run([*cmd, "research-verify", str(bundle)], cwd=checkout,
                       check=True, capture_output=True, env=SUBPROCESS_ENV)
        bundles.append([(bundle / name).read_bytes() for name in ("input.json", "result.json", "manifest.json")])
    if bundles[0] != bundles[1]:
        raise SystemExit("frozen research input, gate result or digest changed")
    return result["evidence_digest"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--operation", choices=("packet", "integrity"), default="packet")
    parser.add_argument("--rows-per-field", type=int, default=5000)
    parser.add_argument("--metadata-bytes", type=int, default=512)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.rows_per_field <= 100_000 or not 0 <= args.metadata_bytes <= 60_000 or args.rounds < 1:
        parser.error("use 1–100000 rows per field, at most 60000 metadata bytes, and at least one round")
    checkouts = (args.before.resolve(), args.after.resolve())
    with tempfile.TemporaryDirectory() as root:
        database = Path(root) / "synthetic.sqlite3"
        seed(database, args.rows_per_field, args.metadata_bytes)
        samples = [[], []]
        for index in range(args.rounds + 1):
            for side in ([0, 1] if index % 2 == 0 else [1, 0]):
                sample = run(checkouts[side], database, args.operation)
                if index:
                    samples[side].append(sample)
        evidence_digest = verify_research(checkouts, database)
    digests = {digest for group in samples for _, _, digest in group}
    if len(digests) != 1:
        raise SystemExit(f"{args.operation} output changed: {sorted(digests)}")
    print(f"Python {sys.version.split()[0]}, SQLite {sqlite3.sqlite_version}, {sys.platform}")
    print(f"{len(FIELDS) * args.rows_per_field + 2:,} synthetic rows; {args.metadata_bytes} padding bytes/row; "
          f"{args.rounds} timed runs per version after one warmup")
    label = "canonical packet excluding generated_at" if args.operation == "packet" else "integrity output"
    print(f"Matching {label} SHA-256: " + digests.pop())
    print(f"Byte-identical research bundles and verified blocker; evidence SHA-256: {evidence_digest}")
    for name, group in zip(("before", "after"), samples):
        print(f"{name}: median {statistics.median(s[0] for s in group):.4f}s, "
              f"median peak {statistics.median(s[1] for s in group) / 1024:.1f} MiB; "
              f"samples {[round(s[0], 4) for s in group]}s")


if __name__ == "__main__":
    main()

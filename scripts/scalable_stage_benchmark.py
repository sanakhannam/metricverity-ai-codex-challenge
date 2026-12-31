"""Measure the shared disk-backed reader on a deterministic synthetic CSV."""
import csv
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from metricverity.staged_dataset import TextFilter, open_staged_dataset


def peak_mib():
    units_per_mib = 1024**2 if sys.platform == "darwin" else 1024
    return getrusage(RUSAGE_SELF).ru_maxrss / units_per_mib


def main():
    with TemporaryDirectory(prefix="metricverity-benchmark-") as temp:
        path = Path(temp) / "synthetic.csv"
        padding = "x" * 900
        with path.open("w", encoding="utf-8", newline="") as target:
            target.write("Employee ID,Status,Monthly Salary,Notes\n")
            for row in range(1, 120_001):
                status = "Active" if row % 2 else "Inactive"
                note = padding if row < 120_000 else "synthetic final marker " + padding
                target.write(f"{row:06d},{status},1.25,{note}\n")
            target.write(f"000001,Active,1.25,{padding}\n")
        assert path.stat().st_size > 97 * 1024**2
        digest = sha256()
        with path.open("rb") as source:
            while chunk := source.read(1024**2):
                digest.update(chunk)
        identity = ("Synthetic fixture", path.name, digest.hexdigest(), None)
        before = peak_mib()
        start = perf_counter()
        with path.open("rb") as source, open_staged_dataset(
            source, identity, scalable=True, approved_duplicates=(120_001,),
        ) as dataset:
            staged = perf_counter()
            with dataset.reader() as original, dataset.reader("Cleaned") as working:
                assert original.info.records == 120_001 and original.info.column_count == 4
                assert original.profile()["quality"]["duplicates"] == 1
                assert original.profile()["quality"]["missing"] == 0
                assert working.info.records == 120_000 and working.record(120_001) is None
                assert original.record(120_001, columns=["Employee ID"]).values == ("000001",)
                assert original.page("last", columns=["Employee ID"]).records[-1].source_id == 120_001
                assert original.page(4000, columns=["Employee ID"]).records[0].source_id == 99_976
                match = working.page(search="final marker", columns=["Employee ID"])
                assert match.matching_records == 1 and match.records[0].source_id == 120_000
                filtered = working.page(filters=[TextFilter("Status", "Inactive", "exact")],
                                        sort="Employee ID", ascending=False, columns=["Employee ID"])
                assert filtered.matching_records == 60_000 and filtered.records[0].source_id == 120_000
                queried = perf_counter()
                assert working.summarize("Monthly Salary")["sum"] == Decimal("150000.00")
                aggregated = perf_counter()
                out = Path(temp) / "export.csv"
                with out.open("w", encoding="utf-8-sig", newline="") as output:
                    working.write_csv(output)
                with out.open(encoding="utf-8-sig", newline="") as output:
                    rows = csv.reader(output)
                    assert next(rows)[0] == "Source row"
                    for position, values in enumerate(rows, 1):
                        assert int(values[0]) == position
                    assert position == 120_000
                exported = perf_counter()
            print(f"source={path.stat().st_size} bytes; rows=120001; columns=4; SQLite={dataset.disk_bytes} bytes")
            print(f"stage/profile={staged-start:.3f}s; queries={queried-staged:.3f}s; "
                  f"SUM={aggregated-queried:.3f}s; full CSV export and ID reconciliation={exported-aggregated:.3f}s")
            print(f"RSS high-water before staging={before:.1f} MiB; whole process={peak_mib():.1f} MiB")


if __name__ == "__main__":
    main()

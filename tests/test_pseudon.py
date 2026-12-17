import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from locations import FILE_STEM_PATTERN, FILE_STEM_PATTERN_HASHED
from pseudon import pseudon
from pseudon.pseudon import (
    NUMERIC_VALUES_TYPE,
    numeric_values_to_arrow,
    parse_numeric_values,
    parse_string_values,
)
import csv_writer


def _parse_all_at_once(cells: list) -> pa.Array:
    """What the code used to do: every row's Decimals in memory at once."""
    return pa.array([parse_numeric_values(c) for c in cells], type=NUMERIC_VALUES_TYPE)


@pytest.mark.parametrize(
    "cells",
    [
        # 10 rows, in batches of 3, including an empty frame and a missing cell
        [
            json.dumps([i + 0.25, -i])
            if i not in (4, 7)
            else ("[]" if i == 4 else None)
            for i in range(10)
        ],
        # every cell missing (eg. a file of string values only)
        [float("nan"), None],
        # no rows at all
        [],
    ],
)
def test_numeric_values_to_arrow_batching(monkeypatch, cells):
    monkeypatch.setattr(pseudon, "NUMERIC_VALUES_BATCH_ROWS", 3)
    batched = numeric_values_to_arrow(pd.Series(cells, dtype=object))
    assert batched.num_chunks == (len(cells) + 2) // 3
    assert batched.combine_chunks().equals(_parse_all_at_once(cells))


def _old_csv_to_table(csv_path: Path) -> pa.Table:
    """The previous csv_to_parquets conversion up to the first table, for comparison."""
    df = pd.read_csv(
        str(csv_path),
        dtype={
            "csn": str,
            "mrn": str,
            "source_variable_id": str,
            "source_channel_id": str,
            "units": str,
            "sampling_rate": "Int32",
            "timestamp": str,
            "location": str,
            "numeric_values": str,
            "string_values": str,
        },
        header=0,
    )
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df["numeric_values"] = df["numeric_values"].apply(parse_numeric_values)
    df["string_values"] = df["string_values"].apply(parse_string_values)
    df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
    schema = pa.schema(
        [
            ("csn", pa.string()),
            ("mrn", pa.string()),
            ("source_variable_id", pa.string()),
            ("source_channel_id", pa.string()),
            ("units", pa.string()),
            ("sampling_rate", pa.int32()),
            ("timestamp", pa.timestamp("us", tz="UTC")),
            ("location", pa.string()),
            ("numeric_values", NUMERIC_VALUES_TYPE),
            ("string_values", pa.list_(pa.string())),
        ]
    )
    return pa.Table.from_pandas(df, schema=schema, preserve_index=True)


def test_csv_to_parquets_matches_old(monkeypatch, tmp_path):
    """Rows arrive out of order, so this also checks that the numeric values stay with
    their rows when sorted."""
    csv_dir = tmp_path / "original-csv"
    monkeypatch.setattr(csv_writer, "WAVEFORM_ORIGINAL_CSV", csv_dir)
    monkeypatch.setattr(pseudon, "CSV_PATTERN", csv_dir / (FILE_STEM_PATTERN + ".csv"))
    monkeypatch.setattr(
        pseudon,
        "ORIGINAL_PARQUET_PATTERN",
        tmp_path / "original-parquet" / (FILE_STEM_PATTERN + ".parquet"),
    )
    monkeypatch.setattr(
        pseudon,
        "PSEUDONYMISED_PARQUET_PATTERN",
        tmp_path / "pseudonymised" / (FILE_STEM_PATTERN_HASHED + ".parquet"),
    )
    monkeypatch.setattr(pseudon, "do_hash", lambda col, value: f"hashed-{col}")

    start = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
    arrival_order = [3, 0, 5, 2, 1, 4]
    for second in arrival_order:
        csv_writer.write_frame(
            # second 5 is an empty frame
            numeric_values=(
                [] if second == 5 else [second * 10 + k * 0.25 for k in range(3)]
            ),
            source_variable_id="27",
            source_channel_id="2",
            observation_datetime=start + timedelta(seconds=second),
            units="uV",
            sampling_rate=300,
            mapped_location_string="SECRET_LOCATION",
            csn="SECRET_CSN",
            mrn="SECRET_MRN",
        )
    date_str = "2026-10-09"
    (tmp_path / "pseudonymised" / date_str).mkdir(parents=True)

    pseudon.csv_to_parquets(
        date_str=date_str,
        original_csn="SECRET_CSN",
        hashed_csn="hashed_csn",
        variable_id="27",
        channel_id="2",
        units="uV",
    )

    stem = f"{date_str}/{date_str}.SECRET_CSN.27.2.uV"
    csv_path = csv_dir / f"{stem}.csv"
    original = pq.read_table(tmp_path / "original-parquet" / f"{stem}.parquet")
    pseudonymised = pq.read_table(
        tmp_path / "pseudonymised" / f"{date_str}/{date_str}.hashed_csn.27.2.uV.parquet"
    )

    # Same data and pandas metadata as the old code would have written
    old_parquet_path = tmp_path / "old.parquet"
    pq.write_table(_old_csv_to_table(csv_path), old_parquet_path)
    old = pq.read_table(old_parquet_path)
    assert original.equals(old)
    assert original.schema.metadata[b"pandas"] == old.schema.metadata[b"pandas"]

    # sorted, with values that belong to each row
    expected_seconds = sorted(arrival_order)
    assert original["timestamp"].to_pylist() == [
        start + timedelta(seconds=s) for s in expected_seconds
    ]
    assert original["numeric_values"].to_pylist() == [
        ([] if s == 5 else [Decimal(str(s * 10 + k * 0.25)) for k in range(3)])
        for s in expected_seconds
    ]

    # pseudonymised has the same values, and only the identifying columns differ
    assert pseudonymised.schema.equals(original.schema, check_metadata=False)
    for name in original.column_names:
        if name in ("csn", "mrn", "location"):
            assert set(pseudonymised[name].to_pylist()) == {f"hashed-{name}"}
        else:
            assert pseudonymised[name].equals(original[name])

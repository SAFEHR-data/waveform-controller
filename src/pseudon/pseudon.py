import functools
import json
import logging
from importlib.metadata import version
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import settings

from locations import (
    CSV_PATTERN,
    ORIGINAL_PARQUET_PATTERN,
    PSEUDONYMISED_PARQUET_PATTERN,
)
from .hashing import do_hash

# As per requirements, compactness is important here.
# decimal32 can have a maximum of 9 significant digits and should
# satisfy our needs, but it only exists in pyarrow >= 19.
# We are currently tied to 18.1 because of PIXL core.
# So for now, use decimal128 instead.
# Not yet tested whether the specified precision
# and scale cause it to be equivalent in size to decimal32.
# See issue #31.
NUMERIC_VALUES_TYPE = pa.list_(pa.decimal128(9, 4))

# Rows of numeric_values to convert at a time, to limit the size of the intermediate
# Arrow string arrays.
NUMERIC_PARSE_BATCH_ROWS = 10_000


def _is_missing_csv_cell(x: Any) -> bool:
    return x is None or x == "" or pd.isna(x)


def parse_numeric_values_column(cells: pd.Series) -> pa.ChunkedArray:
    """Parse a column of JSON number arrays from the CSV (eg. "[1.5, -2.25]") into Arrow
    decimals. Missing cell -> null; "[]" -> empty list.

    We parse in Arrow rather than with json.loads(..., parse_float=Decimal) because
    the latter creates a Python Decimal object for each sample (~112 bytes each,
    including the list pointer), which made peak memory roughly 12-14x the CSV size.

    Values that don't fit NUMERIC_VALUES_TYPE (more than 4 decimal places, or too
    large) raise pa.ArrowInvalid, just as converting Decimals did.
    """
    as_strings = pa.array(cells, type=pa.string(), from_pandas=True)
    batches = [
        _parse_numeric_values_batch(as_strings.slice(start, NUMERIC_PARSE_BATCH_ROWS))
        for start in range(0, len(as_strings), NUMERIC_PARSE_BATCH_ROWS)
    ]
    return pa.chunked_array(batches, type=NUMERIC_VALUES_TYPE)


def _parse_numeric_values_batch(json_arrays: pa.StringArray) -> pa.Array:
    stripped = pc.utf8_trim_whitespace(json_arrays)
    # treat an empty cell as missing
    null_string = pa.scalar(None, pa.string())
    stripped = pc.if_else(pc.equal(stripped, ""), null_string, stripped)
    looks_like_array = pc.and_(
        pc.starts_with(stripped, "["), pc.ends_with(stripped, "]")
    )
    # min_count=0 so that a batch of only missing cells counts as all good
    if not pc.all(looks_like_array, min_count=0).as_py():
        bad = stripped.filter(pc.invert(looks_like_array))
        raise ValueError(f"numeric_values cell is not a JSON array: {bad[0]}")

    # "[1.5, -2.25]" -> "1.5, -2.25" -> ["1.5", "-2.25"] -> decimals
    inner = pc.utf8_trim(stripped, characters="[] \t\r\n")
    is_empty_array = pc.equal(inner, "")
    has_empty_arrays = pc.any(is_empty_array, min_count=0).as_py()
    if has_empty_arrays:
        # splitting "" would give [""], which can't be cast; patch these rows up below
        inner = pc.if_else(is_empty_array, null_string, inner)
    parsed = pc.split_pattern_regex(inner, r"\s*,\s*").cast(NUMERIC_VALUES_TYPE)
    if has_empty_arrays:
        parsed = pc.if_else(
            is_empty_array, pa.scalar([], type=NUMERIC_VALUES_TYPE), parsed
        )
    return parsed


def parse_string_values(x: Any) -> Optional[list[str]]:
    """Parse a JSON array of strings from CSV; empty cell -> None."""
    if _is_missing_csv_cell(x):
        return None
    return [str(i) for i in json.loads(x)]


def csv_to_parquets(
    *,
    date_str: str,
    original_csn: str,
    hashed_csn: str,
    variable_id: str,
    channel_id: str,
    units: str,
) -> None:
    """Convert CSV data (with full identifiers) to two versions in parquet
    format:

    - full identifiers (intended for debugging, NOT to be exported to DSH)
    - pseudonymised identifiers (for export to DSH)

    This is a privacy-sensitive area of code. The two versions of the parquet file
    have different names (hashed vs unhashed CSN). Unhashed CSNs must not appear in
    the uploaded files.
    It might have been more convenient (esp for CLI usage) to pass in the CSV path directly,
    then parse out the sections here to generate both output file names,
    but that is going to be lead to fragile assumptions that eg. element "1" is always the CSN.

    Instead, pass in individual named components of the file path.
    """
    # will pick up the logger config defined in the snakemake job (ie. log to file)
    logger = logging.getLogger(__name__)

    csv_path = Path(
        str(CSV_PATTERN).format(
            date=date_str,
            csn=original_csn,
            variable_id=variable_id,
            channel_id=channel_id,
            units=units,
        )
    )
    original_parquet_path = Path(
        str(ORIGINAL_PARQUET_PATTERN).format(
            date=date_str,
            csn=original_csn,
            variable_id=variable_id,
            channel_id=channel_id,
            units=units,
        )
    )
    # it's in the csv_path and original_parquet_path, but at least nowhere else!
    del original_csn

    logger.info("Turning CSV %s to parquets", csv_path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    original_parquet_path.parent.mkdir(parents=True, exist_ok=True)
    # sampling_rate is null in low-frequency rows. Value columns are
    # JSON arrays; exactly one of numeric_values / string_values is populated per row.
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
        header=0,  # the first line is always the header
    )
    # go from ISO str to pandas timestamp
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df["string_values"] = df["string_values"].apply(parse_string_values)

    # CSV row order follows RabbitMQ arrival, which is not guaranteed chronological.
    df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)

    # Parse the numeric values outside pandas to save memory (see
    # parse_numeric_values_column). Must happen after sorting so the rows line up.
    numeric_values = parse_numeric_values_column(df["numeric_values"])
    # Drop the CSV text. from_pandas will produce an all-null column here, which we
    # then replace with numeric_values.
    df["numeric_values"] = None

    # Convert pandas DataFrame to pyarrow Table with proper types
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
    table = pa.Table.from_pandas(df, schema=schema, preserve_index=True)
    table = _replace_column(table, "numeric_values", numeric_values)

    # mark the parquet files themselves as production or not, and with the version of
    # the code that produced them.
    our_metadata = {
        "instance_name": settings.INSTANCE_NAME,
        "waveform_controller_version": version("waveform_controller"),
    }

    table = add_waveform_metadata_to_table(table, our_metadata)

    pq.write_table(
        table,
        str(original_parquet_path),
        # valid values: {‘NONE’, ‘SNAPPY’, ‘GZIP’, ‘BROTLI’, ‘LZ4’, ‘ZSTD’}
        compression="zstd",
        use_dictionary=True,
        write_statistics=True,
        write_page_index=True,
    )
    logger.info(
        "Done turning CSV %s to original parquet %s", csv_path, original_parquet_path
    )

    safe_columns = [
        "sampling_rate",
        "source_variable_id",
        "source_channel_id",
        "timestamp",
        "units",
        "numeric_values",
        "string_values",
    ]

    df = pseudonymise_relevant_columns(df, safe_columns)
    pseudon_table = pa.Table.from_pandas(df, schema=schema, preserve_index=True)
    # shares memory with the original table's column rather than copying it
    pseudon_table = _replace_column(pseudon_table, "numeric_values", numeric_values)

    # Use same metadata for pseudon, must not contain identifiers!
    pseudon_table = add_waveform_metadata_to_table(pseudon_table, our_metadata)

    hashed_path = Path(
        str(PSEUDONYMISED_PARQUET_PATTERN).format(
            date=date_str,
            hashed_csn=hashed_csn,
            variable_id=variable_id,
            channel_id=channel_id,
            units=units,
        )
    )
    pq.write_table(
        pseudon_table,
        str(hashed_path),
        compression="zstd",
        use_dictionary=True,
        write_statistics=True,
        write_page_index=True,
    )
    logger.info(
        "Done turning CSV %s to pseudonymised parquet %s", csv_path, hashed_path
    )


def write_ehr_parquet(df: pd.DataFrame, ehr_parquet_path: Path):
    schema = pa.schema(
        [
            # for numeric types we match what's in the database, for better or worse
            ("SecrDateTimeRecorded", pa.timestamp("us", tz="UTC")),
            ("SecrSecretions", pa.string()),
            ("SecrSputum", pa.string()),
            ("SecrComments", pa.string()),
            ("TubeEventId", pa.int64()),
            ("TubeDateTimeRecorded", pa.timestamp("us", tz="UTC")),
            ("TubePlacementInstant", pa.timestamp("us", tz="UTC")),
            ("TubeRemovalInstant", pa.timestamp("us", tz="UTC")),
            ("TubeType", pa.string()),
            ("TubeSize", pa.string()),
            ("RepositioningDateTimeRecorded", pa.timestamp("us", tz="UTC")),
            ("RepositioningRepositioned", pa.string()),
            ("RepositioningPositionFrequency", pa.string()),
            ("FlowsheetDateTimeRecorded", pa.timestamp("us", tz="UTC")),
            ("FlowsheetTemperature", pa.float64()),
            ("FlowsheetNoradrenaline", pa.float64()),
            ("FlowsheetMetaraminol", pa.float64()),
            ("FlowsheetPaO2", pa.float64()),
            ("FlowsheetPaCO2", pa.float64()),
            ("FlowsheetUnits", pa.string()),
            ("LabDateTimeRecorded", pa.timestamp("us", tz="UTC")),
            ("LabUnits", pa.string()),
            ("LabCRP", pa.float64()),
            ("LabWCC", pa.float64()),
        ]
    )
    ehr_table = pa.Table.from_pandas(df, schema=schema, preserve_index=True)
    pq.write_table(
        ehr_table,
        str(ehr_parquet_path),
        # valid values: {‘NONE’, ‘SNAPPY’, ‘GZIP’, ‘BROTLI’, ‘LZ4’, ‘ZSTD’}
        compression="zstd",
        use_dictionary=True,
        write_statistics=True,
        write_page_index=True,
        # we do not use flavor="spark" here because that would
        # use legacy INT96 timestamps which are timezone-naive.
    )


def _replace_column(table: pa.Table, name: str, values: pa.ChunkedArray) -> pa.Table:
    """Replace a column, keeping its field definition and the schema metadata."""
    index = table.schema.get_field_index(name)
    return table.set_column(index, table.schema.field(index), values)


def add_waveform_metadata_to_table(
    existing_table: pa.Table, metadata: dict[str, Any]
) -> pa.Table:
    """Replace our metadata in its entirety, leaving untouched metadata we didn't
    set."""

    # Parquet footer metadata is a series of (byte string) key-value pairs.
    # Other users of metadata (eg. pandas) convert their metadata to JSON and store it under
    # a single key (a namespace, effectively), so we'll do the same under our own key.
    waveform_exporter_metadata_key = b"waveform_exporter"

    existing_metadata = existing_table.schema.metadata or {}
    json_byte_string = json.dumps(metadata).encode("utf-8")
    existing_table = existing_table.replace_schema_metadata(
        {**existing_metadata, waveform_exporter_metadata_key: json_byte_string}
    )
    return existing_table


def pseudonymise_relevant_columns(df: pd.DataFrame, safe_columns: list[str]):
    """ "csn", "mrn", "location" are examples of columns that must be pseudonymised.

    However, it's safer to list which columns *don't* need to be pseudonymised. Eg. you
    add a column but forget to consider whether it's sensitive, OR you rename one of the
    known sensitive columns and forget that this will cause privacy to break. This means
    that when you add a new column, you have to add it here if you don't want it to be
    hashed.
    """
    for col in df.columns:
        if col not in safe_columns:
            df[col] = df[col].apply(functools.partial(do_hash, col))
    return df

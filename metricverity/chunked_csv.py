"""Delimited record batching for byte uploads and binary streams."""

from io import TextIOWrapper
from itertools import islice
from pathlib import Path

import pandas as pd

from metricverity.ingestion import (
    MAX_RECORDS, CsvInputError, FileInputError, _check_size, _decode, _delimited_records, _frame,
)


def _batches(records, chunk_size):
    headers = next(records)
    first = 1
    while batch := list(islice(records, chunk_size)):
        end = first + len(batch)
        yield _frame(headers, batch, pd.RangeIndex(first, end))
        first = end
    if first == 1:
        raise FileInputError("Add at least one data record below the header.")


def stream_delimited(source, extension, *, batch_rows=4096, check_dimensions):
    """Yield validated frames from an open binary stream.

    The caller owns the stream and supplies the destination's capacity check.
    Publish staged data only after the iterator is exhausted successfully.
    """
    if extension not in {"csv", "tsv"}:
        raise ValueError("Choose CSV or TSV for delimited stream parsing.")
    if type(batch_rows) is not int or batch_rows < 1:
        raise ValueError("Choose a positive batch size.")

    def checked_lines(lines):
        for line in lines:
            if "\x00" in line:
                raise FileInputError(f"The file contains a null byte. Choose a UTF-8 text {extension.upper()}.")
            yield line

    wrapper = TextIOWrapper(source, encoding="utf-8-sig", newline="")
    try:
        records = _delimited_records(
            checked_lines(wrapper), extension, check_dimensions=check_dimensions,
        )
        yield from _batches(records, batch_rows)
    except UnicodeDecodeError as error:
        raise FileInputError(f"Save the {extension.upper()} with UTF-8 encoding and try again.") from error
    finally:
        wrapper.detach()


def csv_chunks(filename: str, content: bytes, chunk_size: int):
    """Yield ordered text frames; only a fully exhausted iterator verifies the file."""
    if type(chunk_size) is not int or not 1 <= chunk_size <= MAX_RECORDS:
        raise ValueError(f"Choose a chunk size from 1 to {MAX_RECORDS} records.")
    if Path(filename).suffix.lower() != ".csv":
        raise CsvInputError("Choose a file with the .csv extension.")
    try:
        _check_size(content)
        records = _delimited_records(_decode(content, "CSV"), "csv")
        yield from _batches(records, chunk_size)
    except UnicodeDecodeError as error:
        raise CsvInputError("Save the CSV with UTF-8 encoding and try again.") from error
    except FileInputError as error:
        raise CsvInputError(str(error)) from error


def read_chunked_csv(filename: str, content: bytes, chunk_size: int) -> pd.DataFrame:
    """Publish a complete frame only after every batch passes input validation."""
    return pd.concat(list(csv_chunks(filename, content, chunk_size)))

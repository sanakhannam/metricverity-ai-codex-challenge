"""Read-only BigQuery REST ingestion, pending live verification and UI registration."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal
import json
import os
import re

from metricverity.database_ingestion import BATCH_SIZE, Column, Table, budget_value
from metricverity.ingestion import FileInputError


@dataclass(frozen=True)
class BigQuerySettings:
    project: str
    dataset: str
    credentials: object = field(repr=False)
    approve_data_reads: bool = False


def scalar(value):
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, Decimal, float)):
        return str(value)
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise FileInputError("A BigQuery value uses an unsupported type.")


def encoded_field(value, schema):
    def single(item):
        if item is None:
            return None
        if schema.field_type.upper() in {"RECORD", "STRUCT"}:
            return {child.name: encoded_field(item[child.name], child) for child in schema.fields}
        return scalar(item)

    return [single(item) for item in value] if schema.mode == "REPEATED" else single(value)


class BigQuery:
    name = "Google BigQuery"

    @contextmanager
    def connection(self, settings):
        allowed = {item.strip() for item in
                   os.environ.get("METRICVERITY_BIGQUERY_PROJECTS", "").split(",")}
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", settings.project) or settings.project not in allowed:
            raise FileInputError("Configure the authorized BigQuery project on the application host.")
        if settings.dataset and not re.fullmatch(r"[A-Za-z0-9_]{1,1024}", settings.dataset):
            raise FileInputError("Enter a single BigQuery dataset name.")
        if settings.credentials is None:
            raise FileInputError("Configure explicit least-privilege Google credentials.")
        try:
            from google.api_core.exceptions import GoogleAPIError
            from google.auth.exceptions import GoogleAuthError
            from google.cloud import bigquery
        except ImportError:
            raise FileInputError("Install the official Google Cloud BigQuery Python client.") from None

        try:
            with closing(bigquery.Client(project=settings.project, credentials=settings.credentials)) as client:
                yield client, bigquery
        except (GoogleAPIError, GoogleAuthError, OSError):
            raise FileInputError("BigQuery could not read the source. Check authentication, grants and timeout.") from None

    @staticmethod
    def _options():
        return {"retry": None, "timeout": budget_value("STATEMENT_SECONDS", 60, 1800)}

    def test(self, settings):
        with self.connection(settings) as (client, _):
            next(iter(client.list_datasets(project=settings.project, page_size=1, **self._options())), None)

    def schemas(self, settings):
        with self.connection(settings) as (client, _):
            return tuple(item.dataset_id for item in client.list_datasets(
                project=settings.project, page_size=BATCH_SIZE, **self._options()
            ) if not settings.dataset or item.dataset_id == settings.dataset)

    @staticmethod
    def _dataset(settings, name, driver):
        if not re.fullmatch(r"[A-Za-z0-9_]{1,1024}", name) or settings.dataset and name != settings.dataset:
            raise FileInputError("Choose the configured BigQuery dataset.")
        return driver.DatasetReference(settings.project, name)

    def tables(self, settings, schema):
        with self.connection(settings) as (client, driver):
            dataset = self._dataset(settings, schema, driver)
            return tuple(Table(schema, item.table_id) for item in client.list_tables(
                dataset, page_size=BATCH_SIZE, **self._options()
            ) if item.table_type in {"TABLE", "SNAPSHOT"})

    def _metadata(self, client, driver, settings, table):
        dataset = self._dataset(settings, table.schema, driver)
        if not table.name or any(character in table.name for character in (".", "$", "@", "/", "\x00")):
            raise FileInputError("Choose an ordinary BigQuery table or an existing table snapshot.")
        metadata = client.get_table(driver.TableReference(dataset, table.name), **self._options())
        if metadata.table_type not in {"TABLE", "SNAPSHOT"} or metadata.external_data_configuration:
            raise FileInputError("Choose a native BigQuery table or existing table snapshot.")
        constraints = metadata.table_constraints
        primary = set(constraints.primary_key.columns) if constraints and constraints.primary_key else set()
        columns = tuple(Column(field.name, field.field_type + (" REPEATED" if field.mode == "REPEATED" else ""),
                               field.name in primary) for field in metadata.schema)
        if not 1 <= len(columns) <= 1000:
            raise FileInputError("Choose a BigQuery table with between 1 and 1,000 columns.")
        return metadata, columns

    def describe(self, settings, table):
        with self.connection(settings) as (client, driver):
            _, columns = self._metadata(client, driver, settings, table)
            return columns

    @contextmanager
    def rows(self, settings, table):
        if not settings.approve_data_reads:
            raise FileInputError("Approve possible BigQuery data access charges before reading table records.")
        with self.connection(settings) as (client, driver):
            metadata, columns = self._metadata(client, driver, settings, table)
            iterator = client.list_rows(metadata, page_size=BATCH_SIZE, **self._options())

            def records():
                count = 0
                for row in iterator:
                    count += 1
                    values = (encoded_field(row[field.name], field) for field in metadata.schema)
                    yield tuple(json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                                if isinstance(value, (list, dict)) else value for value in values)
                current = client.get_table(metadata.reference, **self._options())
                if (count != iterator.total_rows or count != metadata.num_rows
                        or current.etag != metadata.etag):
                    raise FileInputError("The BigQuery source changed during import. Retry using an existing table snapshot.")

            yield columns, records()

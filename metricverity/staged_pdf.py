"""Stream bounded output from the isolated PDF parser into SQLite staging."""

from contextlib import contextmanager
import json
import subprocess
import sys

from metricverity.ingestion import FileInputError


MAX_MESSAGE = 32 * 1024**2


@contextmanager
def _extract(source, selection=None):
    source.seek(0)
    command = [sys.executable, "-m", "metricverity.pdf_worker"]
    if selection is not None:
        command.append(selection)
    try:
        process = subprocess.Popen(command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as error:
        raise FileInputError("The PDF extraction worker could not be started.") from error
    try:
        def events():
            while line := process.stdout.readline(MAX_MESSAGE):
                if len(line) == MAX_MESSAGE or not line.endswith(b"\n"):
                    raise FileInputError("A PDF table batch exceeds the extraction message budget.")
                event = json.loads(line)
                if event["kind"] == "error":
                    raise FileInputError(event["message"])
                yield event
            status = process.wait()
            if status == 75:
                raise FileInputError("PDF extraction exceeded METRICVERITY_PDF_MEMORY_MIB. Split the PDF or raise the worker budget.")
            if status != 0:
                raise FileInputError("PDF extraction stopped before completion. Try a simpler document or adjust the PDF processing budget.")

        yield events()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()


def pdf_catalog(source):
    with _extract(source) as events:
        event = next(events, None)
        if event is None or event["kind"] != "catalog" or next(events, None) is not None:
            raise FileInputError("The PDF table catalogue could not be validated.")
        return event


def pdf_batches(source, selection, progress, notes=None):
    count = 0
    complete = False
    with _extract(source, selection) as events:
        for event in events:
            if event["kind"] == "rows" and not complete:
                batch = [(event["page"], row) for row in event["rows"]]
                count += len(batch)
                if progress:
                    progress(count)
                yield tuple(event["headers"]), batch
            elif event["kind"] == "complete" and not complete and event["records"] == count and count:
                complete = True
                if notes is not None:
                    notes.update(peak_bytes=event["peak_bytes"], pages=event["pages"])
            else:
                raise FileInputError("The PDF worker did not return a consistent table.")
    if not complete:
        raise FileInputError("The PDF extraction stopped before reporting complete records.")

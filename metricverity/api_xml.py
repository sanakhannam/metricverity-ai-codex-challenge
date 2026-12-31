"""Bounded XML record extraction with no DTD or external entities."""

from xml.parsers import expat

from metricverity.ingestion import FileInputError
from metricverity.staged_json import escape, record_budget


def xml_records(source, selected, *, discover=None):
    source.seek(0)
    parser = expat.ParserCreate(namespace_separator=" ")
    path, nodes, found, ready = [], [], False, []
    remaining = 0
    budget = record_budget()

    def forbidden(*_):
        raise FileInputError("XML DTDs and entity declarations are blocked.")

    def add_size(size):
        nonlocal remaining
        remaining -= size
        if remaining < 0:
            raise FileInputError("An XML record exceeds the configured record budget.")

    def start(name, attributes):
        nonlocal remaining, found
        if len(path) >= 64 or len(attributes) > 1000:
            raise FileInputError("The XML document exceeds the depth or attribute limit.")
        path.append(escape(name))
        current = "/" + "/".join(path)
        if discover is not None and len(path) > 1:
            discover(current)
        if current == selected:
            found = True
            remaining = budget
        if nodes or current == selected:
            add_size(len(name) + sum(len(key) + len(value) for key, value in attributes.items()) + 1)
            nodes.append([name, {"@" + key: value for key, value in attributes.items()}, []])

    def text(value):
        if nodes:
            add_size(len(value))
            nodes[-1][2].append(value)

    def end(_):
        if nodes:
            name, fields, chunks = nodes.pop()
            value = "".join(chunks).strip()
            if value and fields:
                fields["#text"] = value
            item = fields if fields else value
            if nodes:
                parent = nodes[-1][1]
                if name in parent:
                    previous = parent[name]
                    if isinstance(previous, list):
                        previous.append(item)
                    else:
                        parent[name] = [previous, item]
                else:
                    parent[name] = item
            else:
                ready.append(item if isinstance(item, dict) else {"value": item})
        path.pop()

    parser.StartDoctypeDeclHandler = forbidden
    parser.EntityDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    parser.StartElementHandler = start
    parser.CharacterDataHandler = text
    parser.EndElementHandler = end
    try:
        while data := source.read(16 * 1024):
            parser.Parse(data, False)
            yield from ready
            ready.clear()
        parser.Parse(b"", True)
        yield from ready
    except expat.ExpatError:
        raise FileInputError("The API returned malformed XML.") from None
    if selected is not None and not found:
        raise FileInputError("The selected XML collection is missing from an API page.")


def xml_paths(source):
    paths = {}

    def add(path):
        if len(path) > 4096 or len(paths) >= 512 and path not in paths:
            raise FileInputError("The XML document exceeds the collection path budget.")
        paths[path] = paths.get(path, 0) + 1

    for _ in xml_records(source, None, discover=add):
        pass
    if not paths:
        raise FileInputError("The XML document has no selectable record elements.")
    return tuple(sorted(paths, key=lambda path: (-paths[path], path.count("/"), path)))

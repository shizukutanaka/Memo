"""Depth-checked JSON loading helpers.

The standard library decoder materializes every container it parses.  A
small nested document can therefore expand into a much larger object
graph, and sufficiently deep documents also drive the decoder into
recursive descent.  These helpers keep the public json.load/json.loads
calling shape while rejecting excessive container nesting before the
decoder starts allocating that graph.
"""

import json
from typing import IO, Any, Union

# Product-written JSON is shallow: measured exports, configuration,
# templates, sync metadata, backup metadata, locale resources, and delta
# payloads are at most five container levels deep (root included). 64
# leaves more than an order of magnitude of compatibility headroom while
# staying far below the recursion depth where CPython's decoder starts
# failing and bounding the depth-dependent object graph and parser stack
# growth a single nested chain can cause.
MAX_JSON_DEPTH = 64

JsonDocument = Union[str, bytes, bytearray]


def _document_text(document: JsonDocument) -> str:
    """Return a text representation with the same encoding detection as json.loads."""
    if isinstance(document, str):
        return document
    data = bytes(document)
    return data.decode(json.detect_encoding(data))


def validate_json_depth(document: JsonDocument, max_depth: int = MAX_JSON_DEPTH) -> None:
    """Reject JSON whose array/object nesting exceeds max_depth.

    Depth counts arrays and objects, with a top-level container at depth
    1. The scan is a linear syntax scan only: it ignores brackets inside
    strings and deliberately leaves all other JSON validation to the
    standard decoder, so malformed input keeps the standard failure mode.
    Violations are raised as json.JSONDecodeError because callers already
    classify that as a document-shape failure with a parse reason.
    """
    if max_depth < 1:
        raise ValueError("max_depth must be at least 1")

    text = _document_text(document)
    depth = 0
    in_string = False
    escaped = False

    for position, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > max_depth:
                raise json.JSONDecodeError(
                    f"JSON nesting depth exceeds limit of {max_depth}",
                    text,
                    position,
                )
        elif char in "]}":
            depth = max(0, depth - 1)


def loads(s: JsonDocument, *, max_depth: int = MAX_JSON_DEPTH, **kwargs: Any) -> Any:
    """json.loads with a pre-parse container-depth bound."""
    validate_json_depth(s, max_depth=max_depth)
    return json.loads(s, **kwargs)


def load(fp: IO[Any], *, max_depth: int = MAX_JSON_DEPTH, **kwargs: Any) -> Any:
    """json.load with a pre-parse container-depth bound."""
    return loads(fp.read(), max_depth=max_depth, **kwargs)

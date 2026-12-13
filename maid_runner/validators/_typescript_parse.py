"""Private TypeScript parse-session helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Union

from maid_runner.core.ts_module_paths import ts_file_to_module_path

if TYPE_CHECKING:
    from tree_sitter import Parser, Tree


_TYPEOF_IMPORT_TYPE_ARGUMENT = re.compile(
    rb"""<\s*typeof\s+import\s*\(\s*(["'])(?:\\.|(?!\1).)*\1\s*\)\s*>""",
    re.DOTALL,
)
_IMPORT_TYPE_ARGUMENT = re.compile(
    rb"""<\s*import\s*\(\s*(["'])(?:\\.|(?!\1).)*\1\s*\)"""
    rb"""(?:\s*\.\s*[A-Za-z_$][A-Za-z0-9_$]*)+\s*>""",
    re.DOTALL,
)
_IN_PREFIXED_PROPERTY_ERROR = re.compile(rb"in_[A-Za-z_$][A-Za-z0-9_$]*\??\s*:")
_IN_MEMBER_PREFIX = re.compile(rb"\bin_")
_LITERAL_TEXT_NODE_TYPES = frozenset(
    {"string", "string_fragment", "template_string", "comment", "regex"}
)
_UNIQUE_IDENTIFIER = re.compile(
    rb"(?<![A-Za-z0-9_$])unique(?![A-Za-z0-9_$])(?!\s*symbol(?![A-Za-z0-9_$]))"
)


class TypeScriptParseSession:
    __slots__ = ("source_bytes", "tree", "parse_errors", "module_id")

    def __init__(
        self,
        source_bytes: bytes,
        tree: "Tree",
        parse_errors: list[str],
        module_id: str | None,
    ) -> None:
        self.source_bytes = source_bytes
        self.tree = tree
        self.parse_errors = parse_errors
        self.module_id = module_id


def parse_typescript_source(
    source: str,
    file_path: Union[str, Path],
    ts_parser: "Parser",
    tsx_parser: "Parser",
) -> TypeScriptParseSession:
    source_bytes = source.encode("utf-8")
    parser = tsx_parser if str(file_path).endswith((".tsx", ".jsx")) else ts_parser
    tree = parser.parse(source_bytes)
    parse_errors = collect_parse_errors(tree.root_node)
    tree_bytes = source_bytes

    if parse_errors:
        parse_bytes = _sanitize_type_query_imports_for_tree_sitter(source_bytes)
        if parse_bytes != source_bytes:
            sanitized_tree = parser.parse(parse_bytes)
            sanitized_errors = collect_parse_errors(sanitized_tree.root_node)
            if len(sanitized_errors) < len(parse_errors):
                tree = sanitized_tree
                parse_errors = sanitized_errors
                tree_bytes = parse_bytes

    if parse_errors:
        parse_bytes = _sanitize_in_prefixed_property_errors(
            tree_bytes,
            tree.root_node,
        )
        if parse_bytes != tree_bytes:
            sanitized_tree = parser.parse(parse_bytes)
            sanitized_errors = collect_parse_errors(sanitized_tree.root_node)
            if len(sanitized_errors) < len(parse_errors):
                tree = sanitized_tree
                parse_errors = sanitized_errors
                tree_bytes = parse_bytes

    if parse_errors:
        unique_bytes = _mask_unique_identifiers(tree_bytes, tree.root_node)
        if unique_bytes != tree_bytes:
            unique_tree = parser.parse(unique_bytes)
            unique_errors = collect_parse_errors(unique_tree.root_node)
            if len(unique_errors) < len(parse_errors):
                tree_bytes, tree, parse_errors = (
                    unique_bytes,
                    unique_tree,
                    unique_errors,
                )

    if parse_errors:
        repaired_bytes = _repair_object_member_headers(
            tree_bytes, tree.root_node, parser
        )
        if repaired_bytes != tree_bytes:
            repaired_tree = parser.parse(repaired_bytes)
            repaired_errors = collect_parse_errors(repaired_tree.root_node)
            if len(repaired_errors) < len(parse_errors):
                tree_bytes, tree, parse_errors = (
                    repaired_bytes,
                    repaired_tree,
                    repaired_errors,
                )

    if parse_errors and str(file_path).endswith((".tsx", ".jsx")):
        candidate_bytes = tree_bytes
        candidate_tree = tree
        # Every pass consumes at least one eligible ASCII marker. Reparse to
        # expose text contexts hidden by the grammar's earlier error recovery.
        for _ in range(candidate_bytes.count(b"&")):
            repaired_bytes = _sanitize_jsx_text_ampersands(
                candidate_bytes, candidate_tree.root_node
            )
            if repaired_bytes == candidate_bytes:
                break
            candidate_tree = parser.parse(repaired_bytes)
            candidate_errors = collect_parse_errors(candidate_tree.root_node)
            candidate_bytes = repaired_bytes
            if len(candidate_errors) < len(parse_errors):
                tree = candidate_tree
                tree_bytes = candidate_bytes
                parse_errors = candidate_errors
            if not candidate_errors:
                break

    if tree_bytes != source_bytes and str(file_path).endswith((".tsx", ".jsx")):
        parse_errors.extend(_jsx_tag_mismatch_errors(tree.root_node, source_bytes))

    return TypeScriptParseSession(
        source_bytes=source_bytes,
        tree=tree,
        parse_errors=parse_errors,
        module_id=ts_file_to_module_path(file_path, Path(".")) or None,
    )


def _sanitize_type_query_imports_for_tree_sitter(source_bytes: bytes) -> bytes:
    """Normalize valid TS type queries that tree-sitter-typescript rejects.

    Vitest mocks commonly use ``importOriginal<typeof import("module")>()``.
    The grammar version used by tree-sitter-typescript currently reports that
    valid type-query import as an ERROR node. Frontend service modules also use
    valid ``fetchJson<import("module").Type>()`` generic arguments. Replace only
    those generic type arguments with equal-length whitespace so parser byte
    offsets still map back to the original source used by collectors.
    """

    def placeholder(match: re.Match[bytes]) -> bytes:
        text = match.group(0)
        output = bytearray()
        for byte in text:
            if byte in (ord("\n"), ord("\r")):
                output.append(byte)
            else:
                output.append(ord(" "))
        return bytes(output)

    sanitized = _TYPEOF_IMPORT_TYPE_ARGUMENT.sub(placeholder, source_bytes)
    return _IMPORT_TYPE_ARGUMENT.sub(placeholder, sanitized)


def _sanitize_in_prefixed_property_errors(source_bytes: bytes, root: Any) -> bytes:
    """Mask exact valid property prefixes misparsed by tree-sitter-typescript."""
    output = bytearray(source_bytes)
    changed = False
    stack = [root]
    while stack:
        current = stack.pop()
        if current.type == "ERROR":
            error_bytes = source_bytes[current.start_byte : current.end_byte]
            if _IN_PREFIXED_PROPERTY_ERROR.match(error_bytes):
                output[current.start_byte : current.start_byte + 2] = b"xx"
                changed = True
            else:
                for position in _spilled_in_property_header_positions(
                    current, source_bytes
                ):
                    output[position : position + 2] = b"xx"
                    changed = True
            continue
        stack.extend(reversed(current.children))
    return bytes(output) if changed else source_bytes


def _spilled_in_property_header_positions(error: Any, source_bytes: bytes) -> list[int]:
    """Locate next-line property headers misowned by a preceding annotation."""
    annotation = error.parent
    if annotation is None or annotation.type != "type_annotation":
        return []
    property_node = annotation.parent
    if property_node is None or property_node.type != "property_signature":
        return []
    container = property_node.parent
    if container is None or container.type not in ("object_type", "interface_body"):
        return []

    positions: list[int] = []
    children = error.children
    for index, child in enumerate(children):
        if index == 0 or child.type != "identifier":
            continue
        separator = source_bytes[children[index - 1].end_byte : child.start_byte]
        if b"\n" not in separator and b"\r" not in separator:
            continue
        header = source_bytes[child.start_byte : error.end_byte]
        if _IN_PREFIXED_PROPERTY_ERROR.match(header):
            positions.append(child.start_byte)
    return positions


def _mask_unique_identifiers(source_bytes: bytes, root: Any) -> bytes:
    """Rename ``unique`` identifiers that the grammar reads as ``unique symbol``.

    After ``<`` tree-sitter-typescript treats ``unique`` as the start of a
    ``unique symbol`` type argument, so ``i < unique.length`` fails to parse.
    Every ``unique`` outside strings and comments that is not followed by
    ``symbol`` is an ordinary identifier; an equal-length rename keeps byte
    offsets mapped to the original source.
    """
    output = bytearray(source_bytes)
    changed = False
    for match in _UNIQUE_IDENTIFIER.finditer(source_bytes):
        start, end = match.span()
        if _inside_literal_text(root.descendant_for_byte_range(start, end)):
            continue
        output[start:end] = b"xnique"
        changed = True
    return bytes(output) if changed else source_bytes


def _inside_literal_text(node: Any) -> bool:
    while node is not None:
        if node.type == "template_substitution":
            return False
        if node.type in _LITERAL_TEXT_NODE_TYPES:
            return True
        node = node.parent
    return False


def _is_member_name(root: Any, start: int, end: int) -> bool:
    node = root.descendant_for_byte_range(start, end)
    return (
        node.type == "property_identifier"
        and node.start_byte == start
        and node.parent is not None
        and node.parent.type == "property_signature"
        and node.parent.child_by_field_name("name") == node
        and node.parent.parent is not None
        and node.parent.parent.type in ("object_type", "interface_body")
    )


def _repair_object_member_headers(
    source: bytes, original_root: Any, parser: "Parser"
) -> bytes:
    """Let the grammar disambiguate next-line members from labels and literals."""
    spans = [
        match.span()
        for match in _IN_MEMBER_PREFIX.finditer(source)
        if not _is_member_name(original_root, *match.span())
    ]
    if not spans:
        return source
    trial = bytearray(source)
    for start, _ in spans:
        trial[start : start + 2] = b"xx"
    root = parser.parse(bytes(trial)).root_node
    for start, end in spans:
        if not _is_member_name(root, start, end):
            trial[start : start + 2] = source[start : start + 2]
    return bytes(trial)


def _sanitize_jsx_text_ampersands(source_bytes: bytes, root: Any) -> bytes:
    """Mask only ampersand tokens recovered in parser-established JSX text."""
    output = bytearray(source_bytes)
    pending = [root]
    while pending:
        node = pending.pop()
        parent = node.parent
        if node.type in ("&", "&&", "&=") and parent is not None:
            previous = node.prev_sibling
            direct_text_error = (
                parent.type == "ERROR"
                and parent.parent is not None
                and parent.parent.type in ("jsx_element", "jsx_fragment")
            )
            recovered_after_text = (
                parent.type == "ERROR"
                and previous is not None
                and previous.type == "jsx_text"
            )
            if direct_text_error or recovered_after_text:
                for position in range(node.start_byte, node.end_byte):
                    if output[position] == ord("&"):
                        output[position] = ord("x")
        pending.extend(node.children)
    return bytes(output)


def _jsx_tag_name_tokens(name: Any, source_bytes: bytes) -> list[bytes]:
    tokens = []
    pending = [name] if name is not None else []
    while pending:
        node = pending.pop()
        if node.type == "comment":
            continue
        if node.child_count:
            pending.extend(reversed(node.children))
        else:
            tokens.append(source_bytes[node.start_byte : node.end_byte])
    return tokens


def _jsx_tag_mismatch_errors(root: Any, source_bytes: bytes) -> list[str]:
    """Do not turn mismatched JSX tags into success during grammar recovery."""
    errors: list[str] = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "jsx_element":
            opening = node.child_by_field_name("open_tag")
            closing = node.child_by_field_name("close_tag")
            if opening is not None and closing is not None:
                open_name = opening.child_by_field_name("name")
                close_name = closing.child_by_field_name("name")
                if _jsx_tag_name_tokens(
                    open_name, source_bytes
                ) != _jsx_tag_name_tokens(close_name, source_bytes):
                    errors.append(
                        f"Syntax error near line {closing.start_point[0] + 1}"
                    )
        pending.extend(node.named_children)
    return errors


def collect_parse_errors(node: Any) -> list[str]:
    errors: list[str] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "ERROR":
            line = current.start_point[0] + 1
            errors.append(f"Syntax error near line {line}")
            continue
        if getattr(current, "is_missing", False):
            line = current.start_point[0] + 1
            errors.append(f"Missing syntax node near line {line}")
            continue
        stack.extend(reversed(current.children))

    if getattr(node, "has_error", False) and not errors:
        errors.append("Syntax error")

    return errors

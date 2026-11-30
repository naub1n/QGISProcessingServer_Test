"""Publication guard: refuses content which reads or writes the QGIS authentication database.

This is a guard rail, NOT a security boundary: a static analysis of Python can always be bypassed
(names built at run time, `exec`, external programs...). *Using* a configuration through its id
(`authcfg` parameter, `setAuthCfg`, `setAuthConfigId`) stays allowed.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

# Compared in lower case. In any string or file: the database, its password file and variables.
_FILES = ("qgis-auth", "qgis_auth_")
# In Python identifiers and strings (`getattr(QgsApplication, "authManager")`).
_API = (
    "authmanager",
    "qgsauth",
    "authenticationconfig",
    "authenticationdatabase",
    "masterpassword",
    "authsetting",
    "configids",
)


def _python_terms(tree: ast.AST) -> Iterator[str]:
    """Identifiers and string constants; comments are not part of the tree."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, ast.alias):
            yield node.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.keyword) and node.arg:
            yield node.arg
        elif isinstance(node, ast.Constant) and isinstance(node.value, str | bytes):
            value = node.value
            yield value if isinstance(value, str) else value.decode("latin-1")


_EXPAND = "expandAuthConfig"
_URI_CLASS = "QgsDataSourceUri"


def _name(node: ast.AST | None) -> str:
    """`x` for `x`, `a.x` and `a.x(...)`."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_provider_uri(node: ast.AST) -> bool:
    """`<...>.dataProvider().uri()` returns a QgsDataSourceUri."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "uri"
        and _name(node.func.value) == "dataProvider"
    )


def _data_source_uris(tree: ast.AST) -> set[str]:
    """Names of the variables and attributes which visibly hold a QgsDataSourceUri."""
    names: set[str] = set()
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        value = getattr(node, "value", None)
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            targets = [node.target]
        elif isinstance(node, ast.arg) and _name(node.annotation) == _URI_CLASS:
            names.add(node.arg)
        built = isinstance(value, ast.Call) and _name(value) == _URI_CLASS
        annotated = isinstance(node, ast.AnnAssign) and _name(node.annotation) == _URI_CLASS
        if built or annotated or (value is not None and _is_provider_uri(value)):
            names.update(_name(t) for t in targets)
    return names - {""}


def _expanding_read(tree: ast.AST) -> str | None:
    """A read of a data source URI which would replace its `authcfg` by the credentials.

    `expandAuthConfig` is True by default: only a literal `False` is accepted.
    """
    uris = _data_source_uris(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        arguments = [*node.args, *(k.value for k in node.keywords)]
        is_false = [isinstance(a, ast.Constant) and a.value is False for a in arguments]
        if any(k.arg == _EXPAND and not (isinstance(k.value, ast.Constant) and k.value.value is False)
               for k in node.keywords):
            return f"{_EXPAND} différent de False"
        method = _name(node)
        if not isinstance(node.func, ast.Attribute) or method not in {"uri", "connectionInfo"}:
            continue
        receiver = node.func.value
        if arguments:
            refused = not all(is_false)
        else:
            # `uri()` without argument also exists on other classes (database connections...).
            refused = method == "connectionInfo" or (
                _name(receiver) in uris
                or _name(receiver) == _URI_CLASS
                or _is_provider_uri(receiver)
            )
        if refused:
            return f"{method}() sans {_EXPAND}=False"
    return None


def authentication_access(kind: str, data: bytes) -> str | None:
    """The first forbidden element found in a script or model, or None. Never executes `data`."""
    text = data.decode("utf-8", errors="replace").lower()
    found = next((word for word in _FILES if word in text), None)
    if found or kind != "script":
        return found
    try:
        # Parsed from bytes, like the loader does (BOM and coding declaration included).
        tree = ast.parse(data)
    except (SyntaxError, ValueError):
        return None  # the loader cannot run it either and will report the error
    for term in _python_terms(tree):
        lowered = term.lower()
        if any(word in lowered for word in _API + _FILES):
            return term[:80]
    return _expanding_read(tree)

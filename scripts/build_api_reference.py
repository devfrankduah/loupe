"""Write docs/api.md, the reference for loupe_scan's public names, from their docstrings and the comments on their fields.

Run it after changing a public name, its signature, its docstring or a field's comment:

    python scripts/build_api_reference.py

tests/test_api_reference.py fails until docs/api.md matches. Signatures and fields are read from the source, as
written, so the page reads the same on every Python version.
"""

from __future__ import annotations

import ast
import enum
import inspect
import sys
from pathlib import Path

import loupe_scan

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "docs" / "api.md"

INTRODUCTION = """\
# API reference

Every public name in `loupe_scan`, as `from loupe_scan import ...` gives it. [python.md](python.md) shows how to use \
them, with examples. This page is made from their docstrings and the comments on their fields by \
`scripts/build_api_reference.py`, so change those and run it, rather than editing the page.
"""


def _definition(value: object) -> tuple[ast.ClassDef | ast.FunctionDef, list[str]]:
    """value's class or function definition in its module's source, and that source's lines."""
    module = sys.modules[getattr(value, "__module__")]
    source = inspect.getsource(module)
    name = getattr(value, "__name__")
    for node in ast.parse(source).body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == name:
            return node, source.splitlines()
    raise LookupError(f"no definition of {name} in {module.__name__}")


def _comment_above(lines: list[str], node: ast.stmt) -> str:
    """The comment lines right above node, joined, or an empty string."""
    found: list[str] = []
    index = node.lineno - 2
    while index >= 0 and lines[index].strip().startswith("#"):
        found.append(lines[index].strip().removeprefix("#").strip())
        index -= 1
    return _prose(" ".join(reversed(found)))


def _parameters(arguments: ast.arguments, *, skip_self: bool) -> str:
    """The parameter list as the source writes it, with spaces around = after an annotation."""

    def one(argument: ast.arg, default: ast.expr | None) -> str:
        text = argument.arg
        if argument.annotation is not None:
            text += f": {ast.unparse(argument.annotation)}"
        if default is not None:
            text += f" = {ast.unparse(default)}" if argument.annotation is not None else f"={ast.unparse(default)}"
        return text

    positional = [*arguments.posonlyargs, *arguments.args]
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(arguments.defaults)) + list(arguments.defaults)
    parts = [one(argument, default) for argument, default in zip(positional, defaults)]
    if arguments.posonlyargs:
        parts.insert(len(arguments.posonlyargs), "/")
    if arguments.vararg is not None:
        parts.append(f"*{one(arguments.vararg, None)}")
    elif arguments.kwonlyargs:
        parts.append("*")
    parts.extend(one(argument, default) for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults))
    if arguments.kwarg is not None:
        parts.append(f"**{one(arguments.kwarg, None)}")
    if skip_self and parts and parts[0] in ("self", "cls"):
        parts = parts[1:]
    return ", ".join(parts)


def _signature(function: ast.FunctionDef, name: str, *, skip_self: bool = False) -> str:
    returns = "" if function.returns is None else f" -> {ast.unparse(function.returns)}"
    return f"{name}({_parameters(function.args, skip_self=skip_self)}){returns}"


def _prose(text: str) -> str:
    """text with <, > and & escaped, as markdown would otherwise take <style> for a tag, except in code blocks."""
    lines: list[str] = []
    code = False
    for line in text.splitlines():
        code = line.startswith("    ") and (code or not lines or not lines[-1].strip())
        lines.append(line if code else line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return "\n".join(lines)


def _docstring(node: ast.ClassDef | ast.FunctionDef) -> str:
    text = ast.get_docstring(node, clean=True)
    return "" if text is None else _prose(text)


def _function(name: str, value: object) -> list[str]:
    node, _ = _definition(value)
    assert isinstance(node, ast.FunctionDef)
    return [f"### `{_signature(node, name)}`", "", _docstring(node), ""]


def _is_property(function: ast.FunctionDef) -> bool:
    return any(isinstance(decorator, ast.Name) and decorator.id == "property" for decorator in function.decorator_list)


def _class(name: str, value: type) -> list[str]:
    node, lines = _definition(value)
    assert isinstance(node, ast.ClassDef)
    bases = ", ".join(ast.unparse(base) for base in node.bases)
    out = [f"### `{name}`" + (f" ({bases})" if bases else ""), "", _docstring(node), ""]
    if not out[2]:
        raise ValueError(f"loupe_scan.{name} has no docstring for the reference to give")
    members: list[str] = []
    for statement in node.body:
        if isinstance(statement, ast.Assign) and issubclass(value, enum.Enum):
            for target in statement.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    member = f"- `{name}.{target.id}`, `{value[target.id].value!r}`"
                    comment = _comment_above(lines, statement)
                    members.append(f"{member}: {comment}" if comment else member)
        elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            field = statement.target.id
            if not field.startswith("_"):
                member = f"- `{field}: {ast.unparse(statement.annotation)}`"
                comment = _comment_above(lines, statement)
                members.append(f"{member}: {comment}" if comment else member)
        elif isinstance(statement, ast.FunctionDef):
            if statement.name == "__init__":
                out[0] = f"### `{_signature(statement, name, skip_self=True).replace(' -> None', '')}`"
                if bases:
                    out[0] += f" ({bases})"
                continue
            if statement.name.startswith("_"):
                continue
            description = _docstring(statement) or _comment_above(lines, statement)
            if _is_property(statement) and statement.returns is not None:
                member = f"- `{statement.name}: {ast.unparse(statement.returns)}`, a property"
            else:
                member = f"- `{_signature(statement, statement.name, skip_self=True)}`"
            members.append(f"{member}: {' '.join(description.split())}" if description else member)
    if members:
        out.extend([*members, ""])
    return out


def reference() -> str:
    """docs/api.md as the docstrings and comments make it."""
    functions: list[str] = []
    classes: list[str] = []
    enums: list[str] = []
    for name in sorted(loupe_scan.__all__, key=str.lower):
        value = getattr(loupe_scan, name)
        if name == "__version__":
            continue
        if inspect.isfunction(value):
            functions.extend(_function(name, value))
        elif isinstance(value, type) and issubclass(value, enum.Enum):
            enums.extend(_class(name, value))
        elif isinstance(value, type):
            classes.extend(_class(name, value))
        else:
            raise TypeError(f"loupe_scan.{name} is neither a function nor a class, so the reference can't describe it")
    sections = [
        INTRODUCTION,
        "## Functions\n",
        *functions,
        "## Classes\n",
        *classes,
        "## Enums\n",
        'Each is a `str` enum: a member equals its value, so `Kind.COMMENT == "comment"`.\n',
        *enums,
        "## `__version__`\n",
        "The installed version, as a string.\n",
    ]
    return "\n".join(sections).rstrip("\n") + "\n"


def main() -> int:
    OUTPUT.write_text(reference(), encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

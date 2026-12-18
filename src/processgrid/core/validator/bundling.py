"""The types of manifests, with what they take from the schema files of their package.

A type may be kept in a schema file, ``$ref: ../types/vial.schema.json``, or hold references to
such files, which may refer to others in turn. A rule reads a type as one document whose references
name definitions of that document (``processgrid.core.schema.types``). ``bundle`` gives it: each
reference to a file becomes one to a definition in the ``$defs`` of the type, where the schema that
it names is carried, so that the type admits what it admitted, wherever it was written.

``bundle`` also says why a type gives none, and each reason is reported by a rule of its own:

- the type profile rejects it as it is written in the manifest (``Context.type_problems``);
- a reference to a file does not resolve: ``problems``, for ``PGV006``. The file must be inside the
  package and exist, be a JSON document and a schema of the profile, and have the definition
  named; and so must every file that it refers to;
- the type with its files breaks a rule of the profile that the manifest and each file alone keep:
  ``faults``. A cycle of references may run through several files (``PGV007``), and a branch of a
  union may be in a file (``PGV005``).

A fault is always placed in the manifest. One that lies in a file is at the reference of the
manifest through which the file is reached.

Where the files are not given, a type that needs them gives none and no reason: its rules lack a
context that they need, and are not checked. ``files_not_given`` says where that is so.
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, split
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.types import NoSchemaError, Type
from processgrid.core.schema.validation import TYPE_REFERENCE
from processgrid.core.validator.composition import DEFINITIONS, references, rewrite
from processgrid.core.validator.content import normalise, referred_paths
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Found, Manifest, Outside


@dataclass(frozen=True, slots=True)
class Unresolved:
    """A reference to a schema file that does not resolve: where it is written, and why."""

    pointer: str
    reference: str
    reason: str


@dataclass(frozen=True, slots=True)
class Bundle:
    """The type at a type position, ``None`` when it may not be used, and why (see the module).

    ``carried`` are the names of the definitions that come from files.
    """

    type: Type | None
    problems: tuple[Unresolved, ...] = ()
    faults: tuple[Diagnostic, ...] = ()
    carried: frozenset[str] = frozenset()


def definition_at(pointer: str) -> str:
    """Return the name of the definition of a type that ``pointer`` lies in; empty for none."""
    keyword, *below = (*split(pointer), "")
    return below[0] if keyword == "$defs" else ""


def _in_file(reference: str) -> bool:
    return not reference.startswith("#")


def _join(file: str, path: str) -> str:
    """Return ``path``, written in the schema file ``file``, from the directory of the manifest."""
    return normalise(f"{file.rpartition('/')[0]}/{path}")


def _read(context: Context, manifest: Manifest, path: str) -> Type | str:
    """Return the schema in the file ``path``, from the manifest, or why there is none."""
    found = context.resolve_file(manifest, path)
    if isinstance(found, Outside):
        return f"the path '{path}' leads outside the package"
    if not isinstance(found, Found):
        return f"the file '{path}' does not exist{found.reason}"
    if found.content is None:
        return f"the file '{path}' is a manifest, not a JSON document"
    reading = read_json(found.content)
    if not isinstance(reading, Parsed):
        return f"the file '{path}' is not a JSON document"
    schema = Type(reading.value)
    if context.schemas.validate(reading.value, TYPE_REFERENCE) or check_profile(schema):
        return f"the file '{path}' is not a schema of the type profile"
    return schema


def _file(context: Context, manifest: Manifest, path: str) -> Type | str:
    """Return what ``_read`` does, read once for the manifests of one directory."""
    key = (_read, manifest.root, manifest.directory, path)
    return context.memo(key, lambda: _read(context, manifest, path))


def _reason(
    context: Context, manifest: Manifest, path: str, fragment: str, seen: set[str]
) -> str | None:
    """Return why the reference to ``fragment`` of the file ``path`` does not resolve, if so.

    The files that the file refers to are looked at too, each once: ``seen`` are those done.
    """
    schema = _file(context, manifest, path)
    if isinstance(schema, str):
        return schema
    try:
        # The meta-schema admits only a fragment that is a pointer, so the pointer is well formed.
        Type(schema.document, fragment)
    except NoSchemaError:
        return f"the file '{path}' has no schema at '#{fragment}'"
    if path in seen:
        return None
    seen.add(path)
    for _, reference in references(schema.document):
        if _in_file(reference):
            target, _, inner = reference.partition("#")
            reason = _reason(context, manifest, _join(path, target), inner, seen)
            if reason is not None:
                return f"the file '{path}' refers to '{reference}', and {reason}"
    return None


class _Carried:
    """The definitions that a type takes from files, whose references all resolve."""

    def __init__(self, context: Context, manifest: Manifest, own: JsonObject) -> None:
        """Start with none; ``own`` are the definitions of the type itself, which keep theirs."""
        self._context = context
        self._manifest = manifest
        taken = [len(name) for name in own if name.startswith("file")]
        self._suffix = "_" * max(taken, default=0)
        """Makes a name longer than every one of the type that could be the same."""
        self._names: dict[tuple[str, str], str] = {}
        self._definitions: JsonObject = {}
        self.written: dict[str, str] = {}
        """What each definition is in the files: ``<path>#<fragment>``, for a message."""
        self.reached: dict[str, str] = {}
        """The pointer of the reference in the manifest through which each is reached first."""

    def reach(self, reference: str, at: str) -> None:
        """Carry what ``reference``, to a file and written at ``at`` in the manifest, names."""
        path, _, fragment = reference.partition("#")
        self.name(normalise(path), fragment, at)

    def own(self, reference: str) -> str:
        """Return ``reference``, written in the manifest, to a definition of the type.

        A reference to a file was reached before; one to a definition of the type stays.
        """
        if not _in_file(reference):
            return reference
        path, _, fragment = reference.partition("#")
        return DEFINITIONS + self._names[normalise(path), fragment]

    def name(self, target: str, fragment: str, at: str) -> str:
        """Return a reference to the definition that stands for ``fragment`` of the file ``target``.

        ``at`` is the pointer of the reference in the manifest that led here.
        """
        key = (target, fragment)
        if key not in self._names:
            name = f"file{len(self._names)}{self._suffix}"
            # The name is known before the definition is converted: a type may be recursive.
            self._names[key] = name
            self.reached[name] = at
            self.written[name] = f"{target}#{fragment}" if fragment else target
            schema = _file(self._context, self._manifest, target)
            # Every reference resolves, as _reason found.
            assert isinstance(schema, Type)  # noqa: S101 - see above
            found = Type(schema.document, fragment).schema
            self._definitions[name] = self.convert(found, target, at)
        return DEFINITIONS + self._names[key]

    @property
    def definitions(self) -> JsonObject:
        """Return the definitions in the order in which they were reached.

        A recursion is then found from where the manifest enters it, as the author wrote it.
        """
        return {name: self._definitions[name] for name in self._names.values()}

    def convert(self, schema: JsonValue, file: str, at: str) -> JsonValue:
        """Return ``schema``, written in ``file``, with every reference to the definitions."""

        def named(reference: str) -> str:
            path, _, fragment = reference.partition("#")
            return self.name(_join(file, path) if path else file, fragment, at)

        return rewrite(schema, named)

    def placed(self, fault: Diagnostic, position: str) -> Diagnostic:
        """Return ``fault``, found in the bundled type, as it is in the manifest.

        ``position`` is the type position. The message names a file as the author wrote it.
        """
        message = fault.message
        for name, written in self.written.items():
            message = message.replace(f"'{DEFINITIONS}{name}'", f"'{written}'")
        name = definition_at(fault.pointer)
        pointer = self.reached.get(name, position + fault.pointer)
        return replace(fault, pointer=pointer, message=message)


def _bundle(context: Context, manifest: Manifest, pointer: str) -> Bundle:
    schema = Type(manifest.value, pointer).schema
    written = [each for each in references(schema, pointer) if _in_file(each[1])]
    problems: list[Unresolved] = []
    if written and context.world.files_for(manifest.source) is None:
        return Bundle(None)
    for at, reference in written:
        path, _, fragment = reference.partition("#")
        reason = _reason(context, manifest, path, fragment, set())
        if reason is not None:
            problems.append(Unresolved(at, reference, reason))
    if problems or not context.type_accepted(manifest, pointer):
        return Bundle(None, tuple(problems))
    # A type with a reference is an object; without one there is nothing to carry.
    if not (written and isinstance(schema, dict)):
        return Bundle(Type(schema))
    defined = schema.get("$defs")
    own = defined if isinstance(defined, dict) else {}
    carried = _Carried(context, manifest, own)
    for at, reference in written:
        # In the order of the document, so that each is reached by the first that names it.
        carried.reach(reference, at)
    root = rewrite(schema, carried.own)
    kept = {name: rewrite(each, carried.own) for name, each in own.items()}
    assert isinstance(root, dict)  # noqa: S101 - an object stays an object
    bundled = Type({**root, "$defs": {**kept, **carried.definitions}})
    placed = (carried.placed(fault, pointer) for fault in check_profile(bundled))
    faults = {(fault.code, fault.pointer): fault for fault in placed}
    usable = None if faults else bundled
    return Bundle(usable, (), tuple(faults.values()), frozenset(carried.reached))


def bundle(context: Context, manifest: Manifest, pointer: str) -> Bundle:
    """Return the type at the type position ``pointer`` of ``manifest``, computed once."""
    key = (bundle, manifest.source, pointer)
    return context.memo(key, lambda: _bundle(context, manifest, pointer))


def _put(value: JsonValue, place: tuple[str, ...], new: JsonValue) -> JsonValue:
    """Return a copy of ``value`` with ``new`` at ``place``."""
    if not place:
        return new
    # Every type position lies below members of objects only.
    assert isinstance(value, dict)  # noqa: S101 - see above
    return {**value, place[0]: _put(value[place[0]], place[1:], new)}


def bundled(context: Context, manifest: Manifest) -> JsonObject:
    """Return the data of ``manifest`` with every type that may be used as ``bundle`` gives it.

    A type that may not be used stays as it is written. The digest of a manifest is always that of
    the manifest as it was written.
    """
    value: JsonValue = manifest.value
    for pointer in context.type_positions(manifest):
        found = bundle(context, manifest, pointer).type
        if found is not None:
            value = _put(value, tuple(split(pointer)), found.document)
    assert isinstance(value, dict)  # noqa: S101 - a manifest is an object
    return value


def files_not_given(context: Context) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Yield each manifest that refers to files which are not given, with the paths it writes.

    What depends on those files is not checked, and no diagnostic says so.
    """
    for manifest in context.manifests:
        if context.world.files_for(manifest.source) is None:
            paths = tuple(dict.fromkeys(referred_paths(context, manifest)))
            if paths:
                yield manifest.source, paths

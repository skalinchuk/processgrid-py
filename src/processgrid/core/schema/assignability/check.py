"""The walk of the assignability algorithm: ``check`` and ``typed`` over two positions.

Each step is the step of the same number in the specification's ``profiles/assignability.md``.
A step that fails returns ``NotAssignable`` at once: no step tries an alternative after a failure,
so the first failure is the answer.
"""

from collections.abc import Generator
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics.diagnostic import ABSENT, Absent
from processgrid.core.schema.assignability.bounds import (
    Numbers,
    above,
    below,
    count,
    declared,
    integral,
    lower,
    multiple_of,
    numbers,
    off_step,
    unlisted,
    upper,
)
from processgrid.core.schema.assignability.instances import literal_values, pattern_of, valid
from processgrid.core.schema.assignability.patterns import (
    Language,
    RepetitionError,
    TooLargeError,
    check_repetitions,
    counterexample,
)
from processgrid.core.schema.assignability.positions import Node, UndecidedError, follow
from processgrid.core.schema.assignability.values import (
    MAX_EXPONENT,
    TooLargeNumberError,
    exact,
    is_number,
    json_equal,
    kind,
    to_json_number,
)
from processgrid.core.schema.regex import MAX_PROGRAM, PatternTooLargeError
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable, NotAssignable, OverLimit, Verdict

MAX_DEPTH = 256
"""The deepest comparison, ``check`` within ``check``, that is decided."""

_KINDS = ("$ref", "anyOf", "oneOf", "const", "enum", "type")
_TYPES = ("null", "boolean", "string", "integer", "number", "array", "object")
_LENGTHS = ("minLength", "maxLength", "pattern")
_YES = Assignable()

type Assumed = set[tuple[object, ...]]
type Request = tuple[Node, Node]
"""A comparison by ``check`` that a step asks for: a source and a target position."""

type Walk = Generator[Request, Verdict, Verdict]
"""A step of the walk: it yields the comparisons it needs and returns its answer."""


def _no(
    source: Node,
    target: Node,
    reason: str,
    counterexample: JsonValue | Absent = ABSENT,
    *,
    unwitnessed: str | None = None,
) -> NotAssignable:
    """Answer "not assignable" at the two positions, with ``counterexample`` if it is one.

    A candidate is given only when it is valid against the source and invalid against the target,
    each by its whole schema: a step that compares only part of a schema (the pattern of a source
    whose format excludes the string found, or the empty string that stands for a source of length
    0) can find a value that is not one. Without it, the answer is the same, with the reason
    ``unwitnessed`` when the given one is about the value.
    """
    if not isinstance(counterexample, Absent) and not _witnesses(counterexample, source, target):
        return NotAssignable(source.pointer, target.pointer, unwitnessed or reason)
    return NotAssignable(source.pointer, target.pointer, reason, counterexample)


def _witnesses(value: JsonValue, source: Node, target: Node) -> bool:
    """Tell whether ``value`` is valid against the source and invalid against the target.

    Each is the schema of its document at the pointer the answer names, not a schema the
    comparison made there: the key schema ``{}`` of a map without ``propertyNames`` stands at the
    pointer of the map, and a name valid against it is no instance of the map.
    """
    try:
        return valid(value, _written(source)) and not valid(value, _written(target))
    except (UndecidedError, TooLargeNumberError, PatternTooLargeError):
        # A value that cannot be validated is not shown to be a counterexample.
        return False


def _admits(source: Node, value: JsonValue) -> bool:
    """Tell whether a value of a finite part of the source may be one of its instances.

    A value that the source rejects, such as the empty string under ``format: date``, is not one,
    and is not checked against the target. A value that cannot be validated is kept, so that the
    target still has to accept it.
    """
    try:
        return valid(value, source)
    except (UndecidedError, TooLargeNumberError, PatternTooLargeError):
        return True


def _written(node: Node) -> Node:
    """Return the position of the schema the document holds at the pointer of ``node``."""
    return node.at(Type(node.document, node.pointer).schema, node.pointer)


def is_anything(schema: JsonObject) -> bool:
    """Tell whether a schema is of the kind anything: no keyword that gives it another kind."""
    return not any(keyword in schema for keyword in _KINDS)


def _union(schema: JsonObject) -> tuple[str, int] | None:
    """Return the keyword of a union and its number of branches, or ``None`` for no union."""
    for keyword in ("anyOf", "oneOf"):
        branches = schema.get(keyword)
        if isinstance(branches, list):
            return keyword, len(branches)
    return None


def _branches(node: Node, union: tuple[str, int]) -> list[Node]:
    keyword, size = union
    return [node.child(keyword, index) for index in range(size)]


def type_set(node: Node) -> frozenset[str]:
    """Return the JSON types the instances of a schema can have; ``number`` is the non-integers."""
    node, _ = follow(node)
    schema = node.schema
    union = _union(schema)
    if union is not None:
        empty: frozenset[str] = frozenset()
        return empty.union(*(type_set(branch) for branch in _branches(node, union)))
    listed = literal_values(schema)
    if listed is not None:
        return frozenset(kind(value) for value in listed)
    if not declared(schema):
        return frozenset(_TYPES)
    names = set(declared(schema))
    if "number" in names:
        names.add("integer")
    return frozenset(names)


def _strings(schema: JsonObject, name: str) -> list[str]:
    value = schema.get(name)
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _members(schema: JsonObject) -> JsonObject:
    value = schema.get("properties")
    return value if isinstance(value, dict) else {}


def _is_map(schema: JsonObject) -> bool:
    return isinstance(schema.get("additionalProperties"), dict)


def _key_schema(node: Node) -> Node:
    """Return the key schema of a map: its ``propertyNames``, or ``{}`` without them.

    The specification adds ``type: string``; keys are strings, so it changes no answer.
    """
    names = node.schema.get("propertyNames")
    if isinstance(names, dict):
        return node.child("propertyNames")
    return node.anything()


def _advance(walk: Walk, reply: Verdict | None) -> Request | Verdict:
    """Run a step until it asks for a comparison, or until it answers."""
    try:
        # Sending ``None`` starts a generator as ``next`` does: the mutants of this line are
        # equivalent.
        return next(walk) if reply is None else walk.send(reply)  # pragma: no mutate - see above
    except StopIteration as finished:
        answer: Verdict = finished.value
        return answer


class _Comparison:
    """One comparison: the pairs of positions assumed so far.

    ``check`` and the steps under it are generators: where the algorithm compares two positions
    by ``check``, they yield the pair and are sent its answer. ``run`` keeps the comparisons in
    progress on a stack of its own, so that a walk 256 levels deep takes no more of the
    interpreter's stack than a walk one level deep, and the depth of ``check`` within ``check`` is
    the height of that stack.
    """

    def __init__(self) -> None:
        self.assumed: Assumed = set()

    def run(self, source: Node, target: Node) -> Verdict:
        """Answer ``check(source, target)`` and every comparison nested in it."""
        stack = [self.check(source, target)]
        reply: Verdict | None = None
        while True:
            step = _advance(stack[-1], reply)
            if isinstance(step, tuple):
                if len(stack) == MAX_DEPTH:
                    raise step[0].undecided(
                        f"the comparison is nested more than {MAX_DEPTH} levels deep"
                    )
                stack.append(self.check(*step))
                reply = None
            else:
                stack.pop()
                if not stack:
                    return step
                reply = step

    def _assume(self, pair: tuple[object, ...]) -> bool:
        """Tell whether the pair was assumed before; it is assumed from now on."""
        if pair in self.assumed:
            return True
        self.assumed.add(pair)
        return False

    # One return for each step of the algorithm, in the order of the specification.
    def check(self, source: Node, target: Node) -> Walk:  # noqa: PLR0911
        """Compare by ``check(S, T)``: is every instance of the source valid against the target."""
        target, target_followed = follow(target)
        source, source_followed = follow(source)
        if (target_followed or source_followed) and self._assume((source.key, target.key)):
            return _YES
        if is_anything(target.schema):
            return _YES
        union = _union(source.schema)
        if union is not None:
            for branch in _branches(source, union):
                verdict = yield branch, target
                if verdict != _YES:
                    return verdict
            return _YES
        listed = literal_values(source.schema)
        if listed is not None:
            return self._values(source, target, [v for v in listed if valid(v, source)])
        if is_anything(source.schema):
            return _no(source, target, "the source accepts every value; the target does not")
        for name in declared(source.schema):
            verdict = yield from self.typed(source, name, target)
            if verdict != _YES:
                return verdict
        return _YES

    def _values(self, source: Node, target: Node, values: list[JsonValue]) -> Verdict:
        """Check that every value of a finite source is valid against the target."""
        for value in values:
            if not valid(value, target):
                return _no(
                    source,
                    target,
                    f"the target rejects the value {value!r}",
                    value,
                    unwitnessed=f"the target rejects the value {value!r}, which stands for the "
                    "source's values of its type but cannot be validated against the source",
                )
        return _YES

    # One return for each step of the algorithm, in the order of the specification.
    def typed(self, source: Node, name: str, target: Node) -> Walk:  # noqa: PLR0911
        """Compare by ``typed(S, t, T)``: the instances of the source of the JSON type ``name``."""
        selected = yield from self._select(source, name, target)
        if not isinstance(selected, tuple):
            return selected
        name, target = selected
        finite = self._finite(source, name)
        if finite is not None:
            return self._values(source, target, [v for v in finite if _admits(source, v)])
        numeric = name in ("integer", "number")
        if literal_values(target.schema) is not None:
            # Integers that a target's values could cover are enumerated by step 3 already.
            if name == "number":
                return self._numbers(source, target)
            reason = f"the target lists its values; the source has more {name}"
            if name == "integer":
                found = numbers(source.schema, integer=True)
                return _no(source, target, reason, _unlisted(found, target.schema))
            return _no(source, target, reason)
        names = declared(target.schema)
        if name in names or (name == "integer" and "number" in names):
            # Null and boolean, finite parts of the source, never reach a facet.
            if name == "string":
                return self._string(source, target)
            if numeric:
                return self._numbers(source, target, integer=name == "integer")
            return (yield from self._structure(source, name, target))
        if name == "number" and "integer" in names:
            # The step of an integral source is an integer: comparing it as numbers is the same.
            if integral(source.schema):
                return self._numbers(source, target)
            # ``None`` would be as false as ``False``: the mutants of this line are equivalent.
            found = numbers(source.schema, integer=False)  # pragma: no mutate - see above
            # A number of the source off the step 1 when it has one; when every point it lists is
            # an integer, the one found is not a counterexample, and ``_no`` gives none.
            return _no(
                source,
                target,
                "the source admits numbers that are not integers",
                to_json_number(off_step(found, Fraction(1))),
            )
        return _no(source, target, f"the source admits {name} values; the target does not")

    def _select(
        self, source: Node, name: str, target: Node
    ) -> Generator[Request, Verdict, tuple[str, Node] | Verdict]:
        """Follow the target's references and pick the branch of a union the source selects.

        Returns the type and the target to compare the facet with, or the answer when the steps
        of references and of the target union give one.
        """
        while True:
            target, followed = follow(target)
            # Every cycle of the walk also follows a reference of the source in ``check``, whose
            # assumption answers the same one level later: the mutants of this line are equivalent.
            if followed and self._assume(
                (source.key, target.key, name)
            ):  # pragma: no mutate - see above
                return _YES
            if is_anything(target.schema):
                return _YES
            union = _union(target.schema)
            if union is None:
                return name, target
            wanted = {"integer", "number"} if name == "number" else {name}
            candidates = [b for b in _branches(target, union) if type_set(b) & wanted]
            if not candidates:
                return _no(source, target, f"no branch of the target admits {name} values")
            if len(candidates) == 1:
                target = candidates[0]
            elif name == "object":
                return (yield from self._discriminated(source, target, candidates))
            elif integral(source.schema):
                name = "integer"
                target = next(b for b in candidates if "integer" in type_set(b))
            else:
                return _no(
                    source,
                    target,
                    "not decided: the target splits the source's numbers between a branch of "
                    "integers and a branch of other numbers",
                )

    def _finite(self, source: Node, name: str) -> list[JsonValue] | None:
        """Return every value of the source of type ``name``, when they form a finite set."""
        schema = source.schema
        if name == "null":
            return [None]
        if name == "boolean":
            return [False, True]
        if name == "string":
            return [""] if count(schema, "maxLength") == 0 else None
        # The specification also enumerates a source of numbers that are all integers; the facet
        # of numbers enumerates the same points, and answers the same.
        if name == "integer":
            points = numbers(schema, integer=True).points
            if points is not None:
                return [to_json_number(point) for point in points]
        return None

    def _discriminated(self, source: Node, target: Node, candidates: list[Node]) -> Walk:
        """Compare an object with a union of two or more object branches, by their discriminator."""
        tagged = [(branch, self._tags(branch)) for branch in map(_followed, candidates)]
        tags = [branch_tags for _, branch_tags in tagged]
        common = set(tags[0]).intersection(*tags[1:])
        found = None
        for tag in sorted(common):
            values = [branch_tags[tag] for branch_tags in tags]
            if all(not json_equal(a, b) for i, a in enumerate(values) for b in values[i + 1 :]):
                found = tag
                break
        if found is None:
            return _no(source, target, "the target's object branches have no discriminator")
        if found not in _strings(source.schema, "required"):
            return _no(source, target, f"the source does not require the discriminator {found!r}")
        member = follow(source.property(found))[0]
        listed = literal_values(member.schema)
        if listed is None:
            return _no(member, target, f"the source does not list the values of {found!r}")
        for value in listed:
            branch = next((b for b, t in tagged if json_equal(t[found], value)), None)
            if branch is None:
                return _no(
                    member, target, f"no branch of the target has {found} = {value!r}", value
                )
            verdict = yield from self.typed(source.narrow(found, value), "object", branch)
            if verdict != _YES:
                return verdict
        return _YES

    def _tags(self, branch: Node) -> dict[str, JsonValue]:
        """Return the properties a branch requires and fixes by ``const``, with their values."""
        tags: dict[str, JsonValue] = {}
        members = _members(branch.schema)
        for name in _strings(branch.schema, "required"):
            if name in members:
                member = follow(branch.child("properties", name))[0]
                if "const" in member.schema:
                    tags[name] = member.schema["const"]
        return tags

    # The facets of one type.

    def _structure(self, source: Node, name: str, target: Node) -> Walk:
        """Compare the arrays or the objects of the source by their facet."""
        if name == "array":
            return (yield from self._array(source, target))
        if _is_map(source.schema):
            if _is_map(target.schema):
                return (yield from self._map_into_map(source, target))
            return (yield from self._map_into_record(source, target))
        if _is_map(target.schema):
            return (yield from self._record_into_map(source, target))
        return (yield from self._record_into_record(source, target))

    def _string(self, source: Node, target: Node) -> Verdict:
        s, t = source.schema, target.schema
        if "format" in t and s.get("format") != t["format"]:
            return _no(source, target, f"the target requires the format {t['format']!r}")
        if "pattern" in s or "pattern" in t:
            return _languages(source, target)
        least, most = count(s, "minLength") or 0, count(s, "maxLength")
        floor, ceiling = count(t, "minLength") or 0, count(t, "maxLength")
        if least < floor:
            return _no(source, target, f"the source admits strings shorter than {floor}")
        if ceiling is not None and (most is None or most > ceiling):
            return _no(source, target, f"the source admits strings longer than {ceiling}")
        return _YES

    # One return for each rule of the facet, in the order of the specification.
    def _numbers(self, source: Node, target: Node, *, integer: bool = False) -> Verdict:  # noqa: PLR0911
        found = numbers(source.schema, integer=integer)
        if found.points is not None:
            return self._values(source, target, [to_json_number(p) for p in found.points])
        t = target.schema
        if literal_values(t) is not None:
            reason = "the target lists its values; the source has more numbers"
            return _no(source, target, reason, _unlisted(found, t))
        low, high, t_low, t_high = found.low, found.high, lower(t), upper(t)
        if t_low is not None and (
            low is None
            or low.value < t_low.value
            or (low.value == t_low.value and t_low.open and not low.open)
        ):
            reason = "the source admits numbers below the target's lower bound"
            return _no(source, target, reason, to_json_number(below(found, t_low.value)))
        if t_high is not None and (
            high is None
            or high.value > t_high.value
            or (high.value == t_high.value and t_high.open and not high.open)
        ):
            reason = "the source admits numbers above the target's upper bound"
            return _no(source, target, reason, to_json_number(above(found, t_high.value)))
        # The specification combines the target's step with 1 for a target of integers; the source
        # reaching here then has an integer step, and the integers that are multiples of a/b are
        # the multiples of a, so the plain ``multipleOf`` gives the same answer.
        target_step = multiple_of(t)
        if target_step is None:
            return _YES
        # The specification also asks that the source's anchor be a multiple of the target's step;
        # the anchor is a point of the source's lattice, a multiple of its step, so that holds
        # whenever the steps divide.
        if found.step is None or (found.step / target_step).denominator != 1:
            off = to_json_number(off_step(found, target_step))
            return _no(source, target, "the source admits numbers off the target's step", off)
        return _YES

    def _array(self, source: Node, target: Node) -> Walk:
        s, t = source.schema, target.schema
        s_prefix, t_prefix = _prefix(s), _prefix(t)
        least, most = count(s, "minItems") or 0, _most(s, s_prefix)
        floor, ceiling = count(t, "minItems") or 0, _most(t, t_prefix)
        if most is not None and most < least:
            return _YES
        if least < floor:
            return _no(source, target, f"the source admits arrays of fewer than {floor} items")
        if ceiling is not None and (most is None or most > ceiling):
            return _no(source, target, f"the source admits arrays of more than {ceiling} items")
        # The specification ends the items where the source's item is false and skips those where
        # the target's is: neither is reached below the source's maximum once the lengths hold.
        # A further index would compare the same two schemas of the items beyond the prefixes
        # again: the mutants of the range are equivalent.
        for index in range(max(s_prefix, t_prefix) + 1):  # pragma: no mutate - see above
            if most is not None and index >= most:
                break
            verdict = yield _item(source, s_prefix, index), _item(target, t_prefix, index)
            if verdict != _YES:
                return verdict
        unique = t.get("uniqueItems") is True and s.get("uniqueItems") is not True
        if unique and (most is None or most > 1):
            return _no(source, target, "the target requires unique items; the source does not")
        return _YES

    def _record_into_record(self, source: Node, target: Node) -> Walk:
        s, t = source.schema, target.schema
        s_members, t_members = _members(s), _members(t)
        s_required = _strings(s, "required")
        for name in _strings(t, "required"):
            if name not in s_required:
                return _no(source, target, f"the target requires {name!r}; the source does not")
        target_closed = t.get("additionalProperties") is False
        for name in s_members:
            if name in t_members:
                verdict = yield source.property(name), target.child("properties", name)
                if verdict != _YES:
                    return verdict
            elif target_closed:
                return _no(
                    source.property(name), target, f"the target is closed and has no {name!r}"
                )
        if s.get("additionalProperties") is not False:
            if target_closed:
                return _no(source, target, "the source is open; the target is closed")
            for name, member in t_members.items():
                if name not in s_members and not (isinstance(member, dict) and is_anything(member)):
                    return _no(
                        source,
                        target.child("properties", name),
                        f"the open source admits any value of {name!r}",
                    )
        return _YES

    def _record_into_map(self, source: Node, target: Node) -> Walk:
        keys = _key_schema(target)
        values = target.child("additionalProperties")
        for name in _members(source.schema):
            if not valid(name, keys):
                # A name is no instance of the record, so it is no counterexample.
                return _no(source, keys, f"the target's keys exclude {name!r}")
            verdict = yield source.property(name), values
            if verdict != _YES:
                return verdict
        if source.schema.get("additionalProperties") is not False and not (
            is_anything(values.schema) and not any(k in keys.schema for k in _LENGTHS)
        ):
            return _no(source, target, "the source is open; the target constrains every member")
        return _YES

    def _map_into_map(self, source: Node, target: Node) -> Walk:
        verdict = self._string(_key_schema(source), _key_schema(target))
        if verdict != _YES:
            return verdict
        return (yield source.child("additionalProperties"), target.child("additionalProperties"))

    def _map_into_record(self, source: Node, target: Node) -> Walk:
        t = target.schema
        if _strings(t, "required"):
            return _no(source, target, "the target requires properties; a map may have none")
        if t.get("additionalProperties") is False:
            return _no(source, target, "the source is a map; the target is a closed record")
        keys = _key_schema(source)
        values = source.child("additionalProperties")
        for name in _members(t):
            if valid(name, keys):
                verdict = yield values, target.child("properties", name)
                if verdict != _YES:
                    return verdict
        return _YES


def _unlisted(found: Numbers, target: JsonObject) -> JsonValue | Absent:
    """Return a number of the source that a target listing its values does not list."""
    listed = {exact(value) for value in literal_values(target) or [] if is_number(value)}
    value = unlisted(found, listed)
    return ABSENT if value is None else to_json_number(value)


def _language(node: Node) -> Language:
    """Return the strings a string schema admits by its ``pattern`` and its lengths."""
    schema = node.schema
    tree = pattern_of(node).tree if "pattern" in schema else None
    if tree is not None:
        try:
            check_repetitions(tree)
        except RepetitionError as error:
            raise node.undecided(str(error)) from error
    return Language(tree, count(schema, "minLength") or 0, count(schema, "maxLength"))


def _languages(source: Node, target: Node) -> Verdict:
    """Compare two string schemas, one of them with a ``pattern``, by their languages."""
    try:
        found = counterexample(_language(source), _language(target))
    except TooLargeError:
        return OverLimit(
            f"the comparison of the patterns at {source.pointer!r} and {target.pointer!r} needs "
            "more states than the engine allows"
        )
    if found is None:
        return _YES
    unwitnessed = "the source's pattern and lengths admit strings that the target's do not"
    if "format" in source.schema:
        unwitnessed += "; the source's format is not used to exclude them"
    return _no(
        source,
        target,
        f"the source admits {found!r}; the target does not",
        found,
        unwitnessed=unwitnessed,
    )


def _followed(node: Node) -> Node:
    return follow(node)[0]


def _prefix(schema: JsonObject) -> int:
    items = schema.get("prefixItems")
    return len(items) if isinstance(items, list) else 0


def _most(schema: JsonObject, prefix: int) -> int | None:
    """Return the most items: ``maxItems``, with ``items: false`` at most the prefix."""
    most = count(schema, "maxItems")
    if schema.get("items") is False:
        return prefix if most is None else min(most, prefix)
    return most


def _item(node: Node, prefix: int, index: int) -> Node:
    """Return the item at ``index``: of ``prefixItems``, then ``items``, or anything."""
    if index < prefix:
        return node.child("prefixItems", index)
    if "items" in node.schema:
        return node.child("items")
    return node.anything()


def _root(position: Type, *, in_source: bool) -> Node:
    schema = position.schema
    if not isinstance(schema, dict):
        reason = "the position names no schema of the profile"
        raise UndecidedError(reason, position.pointer, in_source=in_source)
    return Node(position.document, position.pointer, schema, in_source)


def compare(source: Type, target: Type) -> Verdict:
    """Run one comparison; a comparison that cannot be completed answers "not decided"."""
    try:
        start = _root(source, in_source=True)
        # ``None`` would be as false as ``False``: the mutants of this line are equivalent.
        end = _root(target, in_source=False)  # pragma: no mutate - see above
        return _Comparison().run(start, end)
    except TooLargeNumberError:
        return OverLimit(
            f"a number of the comparison is 10 to the power {MAX_EXPONENT + 1} or more, or has "
            f"more than {MAX_EXPONENT} decimal places: it is not compared exactly"
        )
    except PatternTooLargeError:
        return OverLimit(
            f"a value of the comparison is to be matched against a pattern that needs more than"
            f" {MAX_PROGRAM} instructions, the most this engine compiles"
        )
    except UndecidedError as error:
        if error.in_source:
            return NotAssignable(error.pointer, target.pointer, f"not decided: {error.reason}")
        return NotAssignable(source.pointer, error.pointer, f"not decided: {error.reason}")

"""The failure that an adapter or the code of a skill reports, with the type of its error."""

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT, Absent


class TypedError(Exception):
    """A failure with an error type, which ``onError`` and ``retry`` of a step can name.

    ``type`` is a core error type that an executor may report, such as ``unavailable``, or a type
    of a package, written ``<package>/<name>``. ``payload`` is JSON data.
    """

    def __init__(
        self,
        type: str,  # noqa: A002 - the name of the member of an error
        message: str | None = None,
        payload: JsonValue | Absent = ABSENT,
    ) -> None:
        """Describe the failure; the message is for people, the payload for the process."""
        super().__init__(type if message is None else f"{type}: {message}")
        self.type: str = type
        self.message: str | None = message
        self.payload: JsonValue | Absent = payload

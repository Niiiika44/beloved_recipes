import traceback

from sqlalchemy.exc import StatementError
from structlog.typing import ExcInfo

DRIVER_MODULES = ("asyncpg.", "sqlalchemy.dialects.")
SAFE_FACTS = ("sqlstate", "constraint_name", "table_name", "column_name")

CAUSED = "\nThe above exception was the direct cause of the following exception:\n\n"
DURING = "\nDuring handling of the above exception, another exception occurred:\n\n"


def render_exc_info(exc_info: ExcInfo) -> str:
    return render_exception(exc_info[1])


def render_exception(error: BaseException) -> str:
    return _render(error, from_database=False, seen=set()).rstrip("\n")


def _render(error: BaseException, *, from_database: bool, seen: set[int]) -> str:
    seen.add(id(error))
    from_database = from_database or _is_database_error(error)
    text = _render_origin(error, from_database=from_database, seen=seen)
    if error.__traceback__ is not None:
        text += "Traceback (most recent call last):\n"
        text += "".join(traceback.format_tb(error.__traceback__))
    text += _describe_database_error(error) if from_database else _describe(error)
    if isinstance(error, BaseExceptionGroup):
        for number, member in enumerate(error.exceptions, start=1):
            if id(member) not in seen:
                text += f"\nException {number} of the group:\n\n"
                text += _render(member, from_database=from_database, seen=seen)
    return text


def _render_origin(error: BaseException, *, from_database: bool, seen: set[int]) -> str:
    cause = error.__cause__
    if cause is not None:
        if id(cause) in seen:
            return ""
        return _render(cause, from_database=from_database, seen=seen) + CAUSED
    context = error.__context__
    if context is None or error.__suppress_context__ or id(context) in seen:
        return ""
    return _render(context, from_database=False, seen=seen) + DURING


def _is_database_error(error: BaseException) -> bool:
    return isinstance(error, StatementError) or type(error).__module__.startswith(DRIVER_MODULES)


def _describe(error: BaseException) -> str:
    return "".join(traceback.format_exception_only(error))


def _describe_database_error(error: BaseException) -> str:
    kind = type(error)
    facts = "".join(
        f" {name}={value}" for name in SAFE_FACTS if (value := getattr(error, name, None))
    )
    return f"{kind.__module__}.{kind.__qualname__}: <message hidden>{facts}\n"

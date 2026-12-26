"""Complete Arrow scalar text for the value browser and clipboard."""

from dataclasses import dataclass
from math import isinf, isnan
from typing import Literal, cast

import pyarrow as pa
import pyarrow.compute as pc

_MAX_COPY_BYTES = 1_048_576


class CellCopyError(ValueError):
    """A cell cannot be copied as complete text."""


@dataclass(frozen=True)
class ScalarContent:
    """Formatted content returned by read_scalar.

    Attributes:
        text: Complete text or an explicit reading-state message.
        metadata: Arrow type and optional size information.
        role: Color category for the displayed value.
    """

    text: str
    metadata: str
    role: Literal["string", "number", "boolean", "muted"]


def scalar_leaf(value: pa.Scalar) -> tuple[pa.Scalar, str]:
    """Unwrap Dictionary, Union and JSON scalars, retaining Arrow storage.

    Return the underlying value and a type description recording its encodings.
    """
    wrappers: list[str] = []
    while (
        isinstance(value, (pa.DictionaryScalar, pa.UnionScalar, pa.JsonScalar))
        and value.is_valid
    ):
        if isinstance(value, pa.DictionaryScalar):
            wrappers.append("dictionary")
        elif isinstance(value, pa.UnionScalar):
            wrappers.append("union")
        else:
            wrappers.append("json")
        member = value.value
        if member is None:
            break
        value = member
    data_type = value.type
    metadata = str(data_type)
    if wrappers:
        metadata += " · " + " → ".join(wrappers)
    return value, metadata


def _check_copy_size(size: int) -> None:
    if size > _MAX_COPY_BYTES:
        raise CellCopyError("Cell exceeds the 1 MiB copy limit.")


def clipboard_text(value: pa.Scalar) -> str:
    """Return the complete payload or raise CellCopyError before copying.

    Check variable-length buffers before decoding strings or expanding hex.
    """
    value, metadata = scalar_leaf(value)
    if not value.is_valid:
        return "null"
    if isinstance(value, (pa.StringScalar, pa.LargeStringScalar, pa.StringViewScalar)):
        _check_copy_size(len(value.as_buffer()))
        return cast(str, value.as_py())
    if isinstance(
        value,
        (
            pa.BinaryScalar,
            pa.LargeBinaryScalar,
            pa.FixedSizeBinaryScalar,
            pa.BinaryViewScalar,
        ),
    ):
        buffer = value.as_buffer()
        _check_copy_size(2 + 2 * len(buffer))
        return "0x" + buffer.to_pybytes().hex()
    content = _typed_content(value, metadata)
    if content is None:
        raise CellCopyError("Copying this value type is not supported.")
    _check_copy_size(len(content.text.encode("utf-8")))
    return content.text


def read_scalar(value: pa.Scalar) -> ScalarContent:
    """Convert an Arrow value into complete text and display metadata.

    ScalarDocument calls this for typed text such as numbers, dates and NULL.
    Strings are materialized in full here. ScalarDocument handles non-empty
    strings and binary directly. Valid binary and container inputs here return
    an unsupported-type message.
    """
    value, metadata = scalar_leaf(value)
    data_type = value.type
    if not value.is_valid:
        return ScalarContent("null", metadata, "muted")
    if (
        pa.types.is_string(data_type)
        or pa.types.is_large_string(data_type)
        or pa.types.is_string_view(data_type)
    ):
        text: str = value.as_py()
        metadata += f" · {len(text):,} characters"
        return ScalarContent(text or '""', metadata, "string")
    return _typed_content(value, metadata) or ScalarContent(
        "Unsupported value type.\nThis type cannot be explored yet.", metadata, "muted"
    )


def _typed_content(value: pa.Scalar, metadata: str) -> ScalarContent | None:
    data_type = value.type
    if pa.types.is_integer(data_type):
        return ScalarContent(str(value.as_py()), metadata, "number")
    if pa.types.is_decimal(data_type):
        return ScalarContent(format(value.as_py(), "f"), metadata, "number")
    if pa.types.is_floating(data_type):
        number: float = value.as_py()
        if isnan(number):
            text = "NaN"
        elif isinf(number):
            text = "+Infinity" if number > 0 else "-Infinity"
        else:
            text = repr(number)
        return ScalarContent(text, metadata, "number")
    if pa.types.is_boolean(data_type):
        return ScalarContent("true" if value.as_py() else "false", metadata, "boolean")
    if (
        pa.types.is_date(data_type)
        or pa.types.is_time(data_type)
        or pa.types.is_timestamp(data_type)
    ):
        text = cast(str, pc.cast(value, pa.string()).as_py())
        return ScalarContent(text, metadata, "number")
    if isinstance(value, pa.DurationScalar):
        unit = cast(pa.DurationType, data_type).unit
        return ScalarContent(f"{value.value} {unit}", metadata, "number")
    if isinstance(value, pa.MonthDayNanoIntervalScalar):
        interval = value.as_py()
        text = f"{interval.months} months, {interval.days} days, {interval.nanoseconds} nanoseconds"
        return ScalarContent(text, metadata, "number")
    if isinstance(value, pa.UuidScalar):
        return ScalarContent(str(value.as_py()), metadata, "string")
    return None

"""Text payloads for copying complete Arrow cells."""

from decimal import Decimal

import pyarrow as pa
import pytest

from parqx.tui.values.scalar import CellCopyError, clipboard_text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (pa.scalar(""), ""),
        (pa.scalar(None, pa.string()), "null"),
        (pa.scalar(None, pa.list_(pa.int64())), "null"),
        (
            pa.scalar('  {"k": "中文"}\r\n\t ', type=pa.json_()),
            '  {"k": "中文"}\r\n\t ',
        ),
        (pa.scalar(Decimal("12.3400")), "12.3400"),
        (pa.scalar(-0.0), "-0.0"),
        (pa.scalar(True), "true"),
        (
            pa.scalar(123, type=pa.timestamp("ns", "UTC")),
            "1970-01-01 00:00:00.000000123Z",
        ),
        (pa.scalar(12, type=pa.duration("ms")), "12 ms"),
    ],
)
def test_clipboard_preserves_literal_content_and_precision(
    value: pa.Scalar, expected: str
) -> None:
    assert clipboard_text(value) == expected


def test_string_budget_counts_utf8_bytes_before_terminal_encoding() -> None:
    text = "é" * 524_288
    assert clipboard_text(pa.scalar(text, type=pa.large_string())) == text
    with pytest.raises(CellCopyError, match="1 MiB"):
        clipboard_text(pa.scalar(text + "!", type=pa.string_view()))


def test_binary_budget_counts_hex_digits_and_prefix() -> None:
    assert clipboard_text(pa.scalar(b"")) == "0x"
    assert clipboard_text(pa.scalar(b"\x00\xff", type=pa.binary(2))) == "0x00ff"
    data = b"\xab" * 524_287
    assert (
        clipboard_text(pa.scalar(data, type=pa.large_binary())) == "0x" + "ab" * 524_287
    )
    with pytest.raises(CellCopyError, match="1 MiB"):
        clipboard_text(pa.scalar(data + b"!", type=pa.binary_view()))


@pytest.mark.parametrize(
    "value",
    [
        pa.scalar([], type=pa.list_(pa.int64())),
        pa.scalar({"name": "Ada"}),
        pa.scalar([], type=pa.map_(pa.int64(), pa.string())),
        pa.scalar([1], type=pa.list_view(pa.int64())),
    ],
)
def test_unsupported_values_never_copy_a_display_message(value: pa.Scalar) -> None:
    with pytest.raises(CellCopyError, match="not supported"):
        clipboard_text(value)

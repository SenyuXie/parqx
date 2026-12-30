"""Construct Parquet fixtures that PyArrow cannot write directly."""

from pathlib import Path


def rewrite_footer(path: Path, replacements: dict[bytes, bytes]) -> None:
    """Replace unique byte sequences in the compact footer and update its length."""
    data = path.read_bytes()
    start = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    footer = data[start:-8]
    for original, replacement in replacements.items():
        assert footer.count(original) == 1
        footer = footer.replace(original, replacement)
    path.write_bytes(
        data[:start] + footer + len(footer).to_bytes(4, "little") + b"PAR1"
    )

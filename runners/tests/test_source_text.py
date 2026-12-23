"""How ``run.py`` decodes the source of the preserved-text assertion: rule 6 of ``compare.md``.

Run it from the root of the repository::

    python -m pytest runners/tests/test_source_text.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

RUNNERS: Final = Path(__file__).resolve().parents[1]
if str(RUNNERS) not in sys.path:
    sys.path.insert(0, str(RUNNERS))

import pytest  # noqa: E402
from run import _source_text  # noqa: E402

TEXT: Final = "Version,26.1;\r\nZone,Z\u00fcrich;\n"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "latin-1"])
def test_an_idf_reads_as_its_text_whatever_its_encoding(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "input.idf"
    path.write_bytes(TEXT.encode(encoding))
    assert _source_text(path) == TEXT


def test_an_epjson_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "input.epJSON"
    path.write_bytes(b'{"Zone": {"Z\xfcrich": {}}}')
    with pytest.raises(UnicodeDecodeError):
        _source_text(path)

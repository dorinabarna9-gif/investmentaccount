from decimal import Decimal
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def approx(value: Decimal | None, expected: str, places: int = 4) -> bool:
    assert value is not None, "value is None"
    q = Decimal(1).scaleb(-places)
    return value.quantize(q) == Decimal(expected).quantize(q)


@pytest.fixture
def v2_csv() -> Path:
    return FIXTURES / "revolut_statement_v2.csv"


@pytest.fixture
def legacy_csv() -> Path:
    return FIXTURES / "revolut_statement_legacy.csv"

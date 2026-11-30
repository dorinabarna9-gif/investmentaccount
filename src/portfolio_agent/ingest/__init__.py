from portfolio_agent.ingest.common import ParseResult
from portfolio_agent.ingest.holdings_yaml import parse_holdings_yaml
from portfolio_agent.ingest.revolut_csv import parse_revolut_csv

__all__ = ["ParseResult", "load_transactions", "parse_holdings_yaml", "parse_revolut_csv"]


def load_transactions(path: str, fmt: str = "auto", **kwargs: object) -> ParseResult:
    """Load transactions from a Revolut CSV or a holdings YAML, auto-detected by extension."""
    from pathlib import Path

    p = Path(path)
    if fmt == "auto":
        fmt = "yaml" if p.suffix.lower() in {".yaml", ".yml"} else "revolut"
    if fmt == "yaml":
        return parse_holdings_yaml(p, **kwargs)  # type: ignore[arg-type]
    if fmt == "revolut":
        return parse_revolut_csv(p, **kwargs)  # type: ignore[arg-type]
    raise ValueError(f"Unknown format: {fmt!r} (expected auto|revolut|yaml)")

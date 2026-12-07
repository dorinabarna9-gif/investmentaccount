"""Discovery: new ideas that fit investor_profile.yaml. Advisory only; it never trades."""

from portfolio_agent.discovery.service import (
    DiscoveryRun,
    Holdings,
    Idea,
    run_discovery,
)

__all__ = ["DiscoveryRun", "Holdings", "Idea", "run_discovery"]

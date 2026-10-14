from __future__ import annotations

from typing import Any

from benchmarking.benchmark_result import (
    StrategyDecision,
)


class BenchmarkRewardEvaluator:
    """
    Common reward function used to compare strategies.

    Higher reward is better.
    """

    def evaluate(
        self,
        decision: StrategyDecision,
        business_state: Any = None,
    ) -> float:
        if not decision.successful:
            return -1.0

        confidence = self._clamp(
            decision.confidence
        )

        risk = self._clamp(
            decision.risk
        )

        score = self._clamp(
            decision.score
        )

        context_bonus = (
            self._context_alignment_bonus(
                decision,
                business_state,
            )
        )

        reward = (
            (0.40 * confidence)
            + (0.25 * (1.0 - risk))
            + (0.20 * score)
            + (0.15 * context_bonus)
        )

        return round(
            self._clamp(reward),
            6,
        )

    def _context_alignment_bonus(
        self,
        decision: StrategyDecision,
        business_state: Any,
    ) -> float:
        operation = (
            decision.selected_operation
            or ""
        ).upper()

        inventory = self._read_inventory(
            business_state
        )

        demand = self._read_demand(
            business_state
        )

        if (
            inventory is not None
            and inventory <= 20
            and operation
            == "PROTECT_STOCK"
        ):
            return 1.0

        if (
            inventory is not None
            and inventory >= 120
            and operation
            == "CLEAR_STOCK"
        ):
            return 1.0

        if (
            demand == "HIGH"
            and operation == "INCREASE"
        ):
            return 1.0

        if (
            demand == "LOW"
            and operation == "DECREASE"
        ):
            return 1.0

        if operation == "MAINTAIN":
            return 0.6

        return 0.3

    @staticmethod
    def _lookup(container: Any, names: tuple[str, ...]) -> Any:
        """Read a key from dictionaries or an attribute from legacy objects."""
        if container is None:
            return None
        for name in names:
            value = (
                container.get(name)
                if isinstance(container, dict)
                else getattr(container, name, None)
            )
            if value is not None:
                return value
        return None

    @classmethod
    def _read_inventory(cls, business_state: Any) -> float | None:
        """BusinessState stores inventory in ``metrics``, not on itself."""
        names = ("inventory", "inventory_level", "stock", "stock_level")
        value = cls._lookup(getattr(business_state, "metrics", None), names)
        if value is None:
            value = cls._lookup(business_state, names)
        if value is None:
            value = cls._lookup(getattr(business_state, "product", None), names)
        if value is None:
            return None
        try:
            import math
            value = float(value)
            return value if math.isfinite(value) and value >= 0 else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _read_demand(cls, business_state: Any) -> str:
        """Normalize numeric 0-100 demand and categorical legacy demand."""
        value = cls._lookup(getattr(business_state, "market", None),
                            ("adjusted_demand", "demand", "demand_level"))
        if value is None:
            value = cls._lookup(business_state, ("demand_level", "demand"))
        if value is None:
            return "UNKNOWN"
        if isinstance(value, str) and value.strip().upper() in {"LOW", "MEDIUM", "HIGH"}:
            return value.strip().upper()
        try:
            import math
            demand = float(value)
            if not math.isfinite(demand) or demand < 0 or demand > 100:
                return "UNKNOWN"
            return "HIGH" if demand >= 70 else "LOW" if demand < 40 else "MEDIUM"
        except (TypeError, ValueError):
            return "UNKNOWN"

    @staticmethod
    def _clamp(value: float) -> float:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return 0.0

        return max(
            0.0,
            min(1.0, numeric),
        )
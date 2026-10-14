"""Assumption-based counterfactual evaluator for ACOS Phase 4.

Independent of MOCRA scores, agent confidence/risk/priority, negotiation
objectives, and published synthetic profit fields. NOT an observed or causal
business-outcome estimator.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class World:
    name: str
    price_elasticity: float
    marketing_spend_elasticity: float
    clearance_fraction: float
    holding_rate: float
    unmet_unit_penalty_inr: float


def load_worlds(config: dict) -> list[World]:
    return [World(**obj) for obj in config["worlds"]]


def heterogeneity(record_id: str, key: str) -> float:
    """Stable +/-15% parameter variation; not drawn from agent scores."""
    digest = hashlib.sha256(f"{record_id}|{key}|acos-phase4-v1".encode()).digest()
    share = int.from_bytes(digest[:8], "big") / (2**64-1)
    return 0.85 + 0.30 * share


def action_fields(item: Any) -> tuple[str, str, float]:
    """Support business action objects or plain fixture dictionaries."""
    action = getattr(item, "business_action", item)
    if isinstance(action, dict):
        return (str(action["action_type"]), str(action["operation"]), float(action.get("value") or 0))
    return (str(action.action_type), str(action.operation), float(action.value or 0))


def simulate(row: dict, actions: Sequence[Any], world: World) -> dict:
    """Return one synthetic-period outcome; never inspect policy identity.

    For multiple PRICE_CHANGE actions, the *last* proposal takes effect.
    This explicit execution semantics allows an IndependentAgents deployment
    variant while retaining the raw-plan conflict/duplicate diagnostics.
    """
    ref_price = float(row["realized_selling_price_inr"])
    unit_cost = float(row["unit_cost_inr"])
    inventory = float(row["inventory_units"])
    observed_sales = float(row["sales"])
    ad_spend = float(row["advertising_cost_inr"])
    ad_budget = float(row["marketing_budget_inr"])
    if any(not math.isfinite(v) for v in (ref_price, unit_cost, inventory, observed_sales, ad_spend, ad_budget)):
        raise ValueError("Non-finite business input")
    if min(ref_price, unit_cost, inventory, observed_sales, ad_spend, ad_budget) < 0 or ref_price <= 0:
        raise ValueError("Negative or zero business input")
    if not 0 <= world.clearance_fraction <= 1:
        raise ValueError("clearance_fraction must be within [0, 1]")

    price_pct = 0.0
    promotion_pct = 0.0
    clearance_pct = 0.0
    price_action_count = 0
    unknown_ops = []
    for item in actions:
        kind, op, value = action_fields(item)
        if kind == "PRICE_CHANGE":
            price_action_count += 1
            if op == "INCREASE":
                price_pct = value
            elif op == "DECREASE":
                price_pct = -value
            elif op == "MAINTAIN":
                price_pct = 0.0
            else:
                unknown_ops.append(f"{kind}:{op}")
        elif kind == "MARKETING_POLICY":
            if op == "INCREASE_PROMOTION":
                # Two proposals of the same domain would use last-writer-wins.
                promotion_pct = max(value, 0.0)
            elif op == "MAINTAIN_CAMPAIGN":
                promotion_pct = 0.0
            else:
                unknown_ops.append(f"{kind}:{op}")
        elif kind == "INVENTORY_POLICY":
            if op == "CLEAR_STOCK":
                clearance_pct = max(0.0, min(100.0, value))
            elif op in {"PROTECT_STOCK", "MAINTAIN_STOCK"}:
                # There is no specified executable intervention. Do not invent one.
                pass
            else:
                unknown_ops.append(f"{kind}:{op}")
        else:
            unknown_ops.append(f"{kind}:{op}")
    if unknown_ops:
        raise ValueError(f"Unknown interventions, cannot score: {unknown_ops}")

    price_multiplier = 1.0 + price_pct / 100.0
    if price_multiplier <= 0:
        raise ValueError("Nonpositive price after proposed adjustment")
    effective_price = ref_price * price_multiplier
    available_extra_ad = max(0.0, ad_budget-ad_spend)
    extra_ad_spend = min(available_extra_ad, ad_spend * promotion_pct / 100.0)

    p_elast = world.price_elasticity * heterogeneity(row["record_id"], "price")
    m_elast = world.marketing_spend_elasticity * heterogeneity(row["record_id"], "marketing")
    demand_multiplier = price_multiplier**(-p_elast)
    ad_multiplier = ((ad_spend + extra_ad_spend) / ad_spend)**m_elast if ad_spend > 0 else 1.0
    expected_demand = observed_sales * demand_multiplier * ad_multiplier

    retail_units = min(expected_demand, inventory)
    unmet_units = max(0.0, expected_demand-inventory)
    remaining_stock = max(0.0, inventory-retail_units)

    # Optional secondary clearance channel is explicitly hypothetical; it is
    # unavailable (zero) in the first three pre-specified worlds.
    clearance_units = remaining_stock * world.clearance_fraction * (clearance_pct / 100.0)
    salvage_price = unit_cost + 0.25*max(ref_price-unit_cost, 0.0)
    clearance_contribution = (salvage_price-unit_cost) * clearance_units
    final_stock = remaining_stock-clearance_units

    retail_revenue = retail_units*effective_price
    clearance_revenue = clearance_units*salvage_price
    contribution = ((effective_price-unit_cost)*retail_units
                    + clearance_contribution
                    - ad_spend-extra_ad_spend
                    - world.holding_rate*unit_cost*final_stock
                    - world.unmet_unit_penalty_inr*unmet_units)
    return {
        "contribution_inr": contribution,
        "revenue_inr": retail_revenue+clearance_revenue,
        "retail_units": retail_units,
        "clearance_units": clearance_units,
        "unmet_units": unmet_units,
        "ending_inventory": final_stock,
        "effective_price_inr": effective_price,
        "incremental_ad_cost_inr": extra_ad_spend,
        "effective_price_change_pct": price_pct,
        "promotion_change_pct": promotion_pct,
        "clearance_policy_pct": clearance_pct,
        "multiple_price_actions": int(price_action_count > 1),
    }

"""Research comparator invariants, including independent method isolation."""
from pathlib import Path
from importlib.util import module_from_spec, spec_from_file_location

from models.business_action import BusinessAction
from models.commerce_decision import CommerceDecision
from models.business_state import BusinessState
from negotiation.conflict_detector import ConflictDetector

_path = Path(__file__).resolve().parents[1] / "experiments" / "ieee_resubmission" / "baseline_comparison.py"
_spec = spec_from_file_location("ieee_baseline_comparison", _path)
mod = module_from_spec(_spec)
_spec.loader.exec_module(mod)


def make(agent, effect, confidence=0.8, *, domain="PRICE_CHANGE", priority=7):
    metadata = {"recommended_price_operation": effect} if domain == "INVENTORY_POLICY" else {}
    action = BusinessAction(action_type=domain, target="SKU", operation=effect if domain == "PRICE_CHANGE" else "PROTECT_STOCK",
                            priority=priority, metadata=metadata)
    return CommerceDecision(agent_id=agent, goal="test", business_action=action,
                            confidence=confidence, risk=0.25)


def test_majority_price_direction_vote_uses_three_agents():
    proposals = [make("PricingAgent", "INCREASE", 0.75),
                 make("InventoryAgent", "INCREASE", 0.70, domain="INVENTORY_POLICY"),
                 make("MarketingAgent", "DECREASE", 0.96)]
    assert mod.choose_plurality(proposals).agent_id == "PricingAgent"
    assert mod.price_effect(proposals[1]) == "INCREASE"


def test_weighted_sum_selects_by_stated_score():
    a = make("A", "INCREASE", 0.95, priority=2)
    b = make("B", "DECREASE", 0.75, priority=9)
    expected = max([a,b], key=mod.weighted_score)
    assert mod.choose_fixed_weighted([a,b]) is expected


def test_rule_based_uses_state_not_acos_winner():
    state = BusinessState(metrics={"inventory": 5}, market={"adjusted_demand": 90.0})
    proposals = [make("PricingAgent", "INCREASE", 0.99), make("InventoryAgent", "PROTECT_STOCK", 0.65)]
    assert mod.choose_rule_based(proposals, state).agent_id == "InventoryAgent"


def test_independent_keeps_conflicts_but_greedy_screens_them():
    proposals = [make("PricingAgent", "INCREASE"), make("MarketingAgent", "DECREASE"),
                 make("InventoryAgent", "INCREASE", domain="INVENTORY_POLICY")]
    detector = ConflictDetector()
    bad, duplicates, _ = mod.assess_plan(proposals, detector)
    assert bad > 0 and duplicates > 0
    good = mod.greedy_compatible(proposals, detector)
    assert mod.assess_plan(good, detector)[:2] == (0, 0)


def test_no_synthetic_business_reward_in_report_fields():
    # The comparator is deliberately limited to structural measurements.
    dataset_fields = set(mod.evaluate_record.__code__.co_consts)
    assert "profit_uplift" not in dataset_fields
    assert "revenue_uplift" not in dataset_fields
    assert len(mod.POLICIES) == 6

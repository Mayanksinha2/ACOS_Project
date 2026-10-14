"""Regression tests for the isolated IEEE correctness patch (not efficacy claims)."""

from __future__ import annotations

import pytest

from ablation_execution.feature_flags import ACOSFeatureFlags, get_active_feature_flags, use_feature_flags
from application.acos_application_service import ACOSApplicationService
from application.business_state_builder import BusinessStateBuilder
from benchmarking.benchmark_result import StrategyDecision
from benchmarking.benchmark_reward_evaluator import BenchmarkRewardEvaluator
from negotiation.conflict_detector import ConflictDetector
from models.commerce_decision import CommerceDecision
from acos_ui.application_adapter import ACOSUIAdapter, ScenarioInput
from acos_ui.presentation import build_final_plan


def state(inventory=15, demand=85, conversion_rate=.03):
    return BusinessStateBuilder.build_from_manual_input(
        product_id="IEEE-PATCH-001", inventory=inventory, demand=demand,
        conversion_rate=conversion_rate, advertising_cost=1200,
        visitors=100, sales=3, revenue=2397, profit=1137, season="FESTIVAL",
        additional_metrics={"current_price": 799.0},
    )


def test_correct_state_reader_uses_nested_inventory_and_numeric_demand():
    evaluator = BenchmarkRewardEvaluator()
    s = state(inventory=320, demand=90)
    assert evaluator._read_inventory(s) == 320
    assert evaluator._read_demand(s) == "HIGH"
    protect = StrategyDecision(strategy_name="test", selected_operation="PROTECT_STOCK")
    clear = StrategyDecision(strategy_name="test", selected_operation="CLEAR_STOCK")
    assert evaluator._context_alignment_bonus(protect, s) == .3
    assert evaluator._context_alignment_bonus(clear, s) == 1.0


def test_absent_state_cannot_infer_stock_shortage_or_strong_demand():
    evaluator = BenchmarkRewardEvaluator()
    assert evaluator._read_inventory(None) is None
    assert evaluator._read_demand(None) == "UNKNOWN"
    assert evaluator._context_alignment_bonus(
        StrategyDecision(strategy_name="test", selected_operation="PROTECT_STOCK"), None
    ) == .3


def test_price_negotiation_is_one_action_and_preserves_inventory():
    r = ACOSApplicationService().run(state())
    assert r.successful and r.negotiation_result is not None
    assert r.final_decision["decision_type"] == "NEGOTIATED"
    assert r.final_decision["result"] is r.negotiation_result
    selected = r.final_decision["coordinated_actions"]
    assert sum(i["business_action"].action_type == "PRICE_CHANGE" for i in selected) == 1
    assert any(i["source"] == "NEGOTIATED_AGREEMENT" and i["agent_id"] == "ACNP" for i in selected)
    assert any(i["business_action"].operation == "PROTECT_STOCK" for i in selected)
    assert len(set(i["proposal_id"] for i in selected)) == len(selected)
    # Raw proposals must remain unchanged for decision provenance.
    assert len(r.proposals) == 3
    assert any(p.business_action.operation == "DECREASE" for p in r.proposals)
    assert all(i["agent_id"] != "MarketingAgent" for i in selected)


@pytest.mark.parametrize("flags", [
    ACOSFeatureFlags(),
    ACOSFeatureFlags(enable_negotiation=False),
    ACOSFeatureFlags(enable_mocra=False),
    ACOSFeatureFlags(enable_conflict_detection=False),
    ACOSFeatureFlags(enable_negotiation=False, enable_mocra=False),
])
def test_no_executable_plan_contains_pairwise_conflicts(flags):
    with use_feature_flags(flags):
        r = ACOSApplicationService().run(state())
    assert r.successful, r.errors
    actions = r.final_decision["coordinated_actions"]
    detector = ConflictDetector()
    for i, first in enumerate(actions):
        for second in actions[i + 1:]:
            c = detector.compare(
                CommerceDecision(agent_id=first["agent_id"], goal="", business_action=first["business_action"]),
                CommerceDecision(agent_id=second["agent_id"], goal="", business_action=second["business_action"]),
            )
            assert c.conflict_type not in {"HARD_CONFLICT", "SOFT_CONFLICT"}, c
    # No two actions can modify the same policy on the same product.
    assert len({(x["business_action"].target, x["business_action"].action_type)
                for x in actions}) == len(actions)


def test_disable_negotiation_suppresses_real_engine(monkeypatch):
    service = ACOSApplicationService()
    def fail(*args, **kwargs):
        raise AssertionError("Disabled negotiation engine was called")
    monkeypatch.setattr(service.decision_manager._negotiation_engine, "negotiate", fail)
    with use_feature_flags(ACOSFeatureFlags(enable_negotiation=False)):
        r = service.run(state())
    assert r.conflict_count > 0 and r.negotiation_required
    assert r.negotiation_result is None and r.final_decision["decision_type"] == "MOCRA"


def test_disable_conflict_detection_skips_detector_and_negotiation(monkeypatch):
    service = ACOSApplicationService()
    def fail(*args, **kwargs):
        raise AssertionError("Disabled conflict detector was called")
    monkeypatch.setattr(service.decision_manager._conflict_detector, "compare", fail)
    with use_feature_flags(ACOSFeatureFlags(enable_conflict_detection=False)):
        r = service.run(state())
    assert r.conflicts == [] and not r.negotiation_required
    assert r.negotiation_result is None
    assert len(r.final_decision["coordinated_actions"]) == 1


def test_disable_mocra_does_not_call_mocra_resolver(monkeypatch):
    service = ACOSApplicationService()
    def fail(*args, **kwargs):
        raise AssertionError("Disabled MOCRA was called")
    monkeypatch.setattr(service.decision_manager._mocra, "resolve", fail)
    with use_feature_flags(ACOSFeatureFlags(enable_mocra=False)):
        r = service.run(state())
    assert r.successful and r.mocra_result is None
    assert r.final_decision["selection_method"] == "HIGHEST_CONFIDENCE"
    assert r.metadata["selection_method"] == "HIGHEST_CONFIDENCE"
    assert get_active_feature_flags() == ACOSFeatureFlags()


def test_dashboard_does_not_show_excluded_marketing_as_executed():
    payload = ACOSUIAdapter().run_payload(ScenarioInput(
        product_id="IEEE-DASHBOARD", inventory=15, demand=85,
        conversion_rate=.03, visitors=100, sales=3, advertising_cost=1200,
    ))
    plan = build_final_plan(payload)
    assert plan.inventory_operation == "PROTECT_STOCK"
    assert plan.marketing_operation == "NO_CHANGE"

from pathlib import Path
import json
import math
import sys

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"code"))
from outcome_model import load_worlds, simulate

WORLDS=load_worlds(json.loads((Path(__file__).resolve().parents[1]/"configs"/"worlds.json").read_text()))
ROW={"record_id":"case1","realized_selling_price_inr":"100","unit_cost_inr":"50",
     "inventory_units":"1000","sales":"100","advertising_cost_inr":"100",
     "marketing_budget_inr":"200"}


def test_no_action_respects_baseline():
    out=simulate(ROW,[],WORLDS[1]);assert out["retail_units"]==100
    assert out["effective_price_inr"]==100
    assert out["incremental_ad_cost_inr"]==0


def test_price_increase_reduces_demand():
    base=simulate(ROW,[],WORLDS[1])
    inc=simulate(ROW,[{"action_type":"PRICE_CHANGE","operation":"INCREASE","value":10}],WORLDS[1])
    assert inc["retail_units"] < base["retail_units"]
    assert inc["effective_price_inr"]==pytest.approx(110)


def test_discount_raises_demand_but_not_guaranteed_profit():
    base=simulate(ROW,[],WORLDS[0])
    disc=simulate(ROW,[{"action_type":"PRICE_CHANGE","operation":"DECREASE","value":20}],WORLDS[0])
    assert disc["retail_units"] > base["retail_units"]
    assert disc["contribution_inr"] < base["contribution_inr"]


def test_promotion_respects_budget():
    row=dict(ROW,marketing_budget_inr="105")
    out=simulate(row,[{"action_type":"MARKETING_POLICY","operation":"INCREASE_PROMOTION","value":50}],WORLDS[1])
    assert out["incremental_ad_cost_inr"]==5
    assert out["retail_units"]>100


def test_inventory_constraint_and_no_overselling():
    row=dict(ROW,inventory_units="7")
    out=simulate(row,[],WORLDS[1]);assert out["retail_units"]==7
    assert out["unmet_units"]>0
    assert out["ending_inventory"]==0


def test_advisory_inventory_effect_not_fabricated():
    base=simulate(ROW,[],WORLDS[1])
    for op in ("PROTECT_STOCK","MAINTAIN_STOCK","CLEAR_STOCK"):
        out=simulate(ROW,[{"action_type":"INVENTORY_POLICY","operation":op,"value":20}],WORLDS[1])
        assert out["contribution_inr"]==base["contribution_inr"]


def test_clearance_channel_is_explicitly_conditional():
    base=simulate(ROW,[],WORLDS[3])
    out=simulate(ROW,[{"action_type":"INVENTORY_POLICY","operation":"CLEAR_STOCK","value":25}],WORLDS[3])
    assert out["clearance_units"]>0
    assert out["ending_inventory"]<base["ending_inventory"]


def test_overlapping_price_actions_last_writer_wins():
    a={"action_type":"PRICE_CHANGE","operation":"INCREASE","value":10}
    b={"action_type":"PRICE_CHANGE","operation":"DECREASE","value":20}
    out=simulate(ROW,[a,b],WORLDS[1]);assert out["effective_price_inr"]==pytest.approx(80)
    rev=simulate(ROW,[b,a],WORLDS[1]);assert rev["effective_price_inr"]==pytest.approx(110)
    assert out["multiple_price_actions"]==1


def test_unknown_implementation_fails_closed():
    with pytest.raises(ValueError):simulate(ROW,[{"action_type":"OTHER","operation":"HYPOTHETICAL","value":4}],WORLDS[1])


def test_simulator_cannot_access_agent_scores():
    class Action:
        action_type="PRICE_CHANGE"
        operation="DECREASE"
        value=10
    a=Action();a.confidence=0.99;a.risk=0.01;a.priority=10
    first=simulate(ROW,[a],WORLDS[1])["contribution_inr"]
    a.confidence=0.01;a.risk=0.99;a.priority=1
    assert first==simulate(ROW,[a],WORLDS[1])["contribution_inr"]


def test_all_worlds_valid_and_finite():
    for w in WORLDS:
        out=simulate(ROW,[],w)
        assert all(math.isfinite(v) for v in out.values())

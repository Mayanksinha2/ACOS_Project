"""Regression tests for Phase 6 learning integration and safe-input behavior."""
from __future__ import annotations
import math
from pathlib import Path

from acos_ui.learning_knowledge_sync import LearningKnowledgeSynchronizer
from acos_ui.learning_store import PersistentLearningStore
from application.acos_application_service import ACOSApplicationService
from application.business_state_builder import BusinessStateBuilder
from knowledge.knowledge_base import KnowledgeBase


def normal_state():
    return BusinessStateBuilder.build_from_manual_input(
        product_id='P1',inventory=100,demand=65,conversion_rate=.04,
        advertising_cost=400,visitors=1000,sales=50,revenue=30000,profit=5000)


def test_empty_injected_knowledge_base_is_used_exactly(tmp_path):
    kb=KnowledgeBase(storage_path=str(tmp_path/'knowledge.json'),auto_load=False,auto_save=False)
    assert not bool(kb)  # Crucial: empty KB is false-ish because it implements __len__.
    store=PersistentLearningStore(tmp_path/'outcomes.sqlite')
    sync=LearningKnowledgeSynchronizer(store,knowledge_base=kb)
    assert sync.knowledge_base is kb
    assert sync.synchronize()==[]
    assert not (Path('data')/'knowledge_base.json').exists() or sync.knowledge_base is kb


def test_run_safely_does_not_raise_on_invalid_input():
    service=ACOSApplicationService()
    for x in (None,'wrong-type'):
        result=service.run_safely(x)
        assert result.status=='FAILED'
        assert result.errors
        assert not result.successful


def test_run_safely_rejects_negative_inventory_direct_business_state():
    service=ACOSApplicationService()
    s=normal_state();s.metrics['inventory']=-4
    r=service.run_safely(s)
    assert r.status=='FAILED' and 'inventory' in ' '.join(r.errors)


def test_run_safely_rejects_nonfinite_market_demand():
    service=ACOSApplicationService()
    for value in (math.nan,math.inf,-math.inf):
        s=normal_state();s.market['demand']=value
        r=service.run_safely(s)
        assert r.status=='FAILED' and 'demand' in ' '.join(r.errors)


def test_valid_state_recovers_after_failure():
    service=ACOSApplicationService()
    bad=normal_state();bad.metrics['inventory']=-1
    assert service.run_safely(bad).status=='FAILED'
    good=service.run_safely(normal_state())
    assert good.successful
    assert good.final_decision


class FakeFeedbackStats:
    def agent_statistics(self):
        return [{"agent":"MarketingAgent","decision_count":5,"average_reward":-0.18,
                 "minimum_reward":-0.3,"maximum_reward":0.0,"success_rate":0.0,
                 "failure_rate":1.0,"reliability":0.4}]
    def operation_statistics(self):
        return [{"operation":"DECREASE","decision_count":5,"average_reward":-0.18,
                 "success_rate":0.0}]


def test_cumulative_feedback_idempotence(tmp_path):
    kb=KnowledgeBase(storage_path=str(tmp_path/'k.json'),auto_load=False,auto_save=False)
    bridge=LearningKnowledgeSynchronizer(FakeFeedbackStats(),kb)
    bridge.synchronize()
    before=[(e.unique_key,e.confidence,e.occurrence_count) for e in kb.get_all()]
    bridge.synchronize()
    after=[(e.unique_key,e.confidence,e.occurrence_count) for e in kb.get_all()]
    assert before==after
    assert all(e.occurrence_count==1 for e in kb.get_all())


def test_knowledge_retraction_after_evidence_no_longer_supported(tmp_path):
    kb=KnowledgeBase(storage_path=str(tmp_path/'k.json'),auto_load=False,auto_save=False)
    store=FakeFeedbackStats()
    bridge=LearningKnowledgeSynchronizer(store,kb)
    bridge.synchronize()
    assert len(kb.get_all(active_only=True))==2
    store.agent_statistics=lambda:[]
    store.operation_statistics=lambda:[]
    bridge.synchronize()
    assert len(kb.get_all(active_only=True))==0

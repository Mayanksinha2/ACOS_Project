"""Fixtures for older standalone prototype checks promoted to pytest tests.

All mutable persistence is isolated in pytest temporary directories. The
research experiment runner does not depend on these fixtures.
"""
from pathlib import Path

import pytest


@pytest.fixture
def knowledge_base(tmp_path):
    from knowledge.knowledge_base import KnowledgeBase
    from knowledge.knowledge_integrator import KnowledgeIntegrator
    from test_knowledge_base import build_scoe_report

    base = KnowledgeBase(storage_path=str(tmp_path / "knowledge.json"), auto_load=False, auto_save=True)
    KnowledgeIntegrator(base).integrate_report(build_scoe_report())
    return base


@pytest.fixture
def storage_path(knowledge_base):
    return str(knowledge_base.storage_path)


@pytest.fixture
def original_knowledge_base(knowledge_base):
    return knowledge_base


@pytest.fixture
def calculator(knowledge_base):
    from test_knowledge_feedback_loop import FakeBaseScoreCalculator
    from knowledge.knowledge_advisor import KnowledgeAdvisor
    from knowledge.knowledge_guided_score_calculator import KnowledgeGuidedScoreCalculator

    base = knowledge_base
    advisor = KnowledgeAdvisor(knowledge_base=base, minimum_confidence=0.40, maximum_adjustment=0.30)
    return KnowledgeGuidedScoreCalculator(base_score_calculator=FakeBaseScoreCalculator(), knowledge_advisor=advisor)


@pytest.fixture
def report():
    from learning.learning_engine import LearningEngine
    from learning.self_optimization_engine import SelfOptimizationEngine
    from test_self_optimization_engine import build_experience_memory

    memory = build_experience_memory()
    return SelfOptimizationEngine(experience_memory=memory, learning_engine=LearningEngine(memory),
                                  strong_agent_threshold=0.70, weak_agent_threshold=0.45,
                                  strong_operation_threshold=0.40, weak_operation_threshold=-0.20,
                                  minimum_operation_experiences=2).analyze_system()

"""IEEE Phase-5 interventions: distinguish functioning switches from claims of efficacy."""
import pytest

from ablation_execution.feature_flags import ACOSFeatureFlags, get_active_feature_flags, use_feature_flags
from application.acos_application_service import ACOSApplicationService
from application.business_state_builder import BusinessStateBuilder
from negotiation.score_calculator import ScoreCalculator


def _state(inventory=15,demand=85):
    return BusinessStateBuilder.build_from_manual_input(
        product_id='P5',inventory=inventory,demand=demand,conversion_rate=0.03,
        advertising_cost=1200,visitors=100,sales=3,revenue=2397,profit=1137,
        season='FESTIVAL',additional_metrics={'current_price':799.0})


def test_new_flags_default_enabled():
    flags=ACOSFeatureFlags()
    assert flags.enable_knowledge_adjustment is True
    assert flags.enable_compatible_action_preservation is True
    assert get_active_feature_flags()==flags


def test_no_compatible_preservation_keeps_only_primary_or_negotiated_action():
    service=ACOSApplicationService()
    with use_feature_flags(ACOSFeatureFlags(enable_compatible_action_preservation=False)):
        result=service.run(_state())
    assert result.successful
    assert len(result.final_decision['coordinated_actions'])==1
    assert len(result.final_decision['excluded_actions'])>=1
    assert any(x['reason']=='PRESERVATION_DISABLED_BY_ABLATION'
               for x in result.final_decision['excluded_actions'])
    assert get_active_feature_flags()==ACOSFeatureFlags()


def test_disabled_knowledge_short_circuits_advisor(monkeypatch):
    service=ACOSApplicationService()
    score_wrapper=service.decision_manager._mocra.score_calculator
    def fail(*args,**kwargs):
        raise AssertionError('KnowledgeAdvisor.advise called when disabled')
    monkeypatch.setattr(score_wrapper.knowledge_advisor,'advise',fail)
    with use_feature_flags(ACOSFeatureFlags(enable_knowledge_adjustment=False)):
        result=service.run(_state())
    assert result.successful and result.mocra_result is not None
    assert all(x['score_details']['knowledge_applied'] is False
               for x in result.mocra_result.ranking)
    assert all(x['score_details']['knowledge_modifier']==0
               for x in result.mocra_result.ranking)


def test_disabled_preservation_avoids_screening_additional_proposals(monkeypatch):
    service=ACOSApplicationService()
    with use_feature_flags(ACOSFeatureFlags(enable_compatible_action_preservation=False)):
        result=service.run(_state())
    assert result.successful
    assert len(result.final_decision['coordinated_actions'])==1


@pytest.mark.parametrize('weights',[(0.4,0.3,0.3),(1.0,0.0,0.0),(0.0,1.0,0.0),
                                    (0.0,0.0,1.0),(0.35,0.35,0.3)])
def test_weights_sum_to_one_and_pipeline_executes(weights):
    service=ACOSApplicationService()
    wrapper=service.decision_manager._mocra.score_calculator
    wrapper.base_score_calculator=ScoreCalculator(*weights)
    result=service.run(_state())
    assert result.successful
    assert result.mocra_result is not None
    assert len(result.mocra_result.ranking)==3
    assert 0 <= result.mocra_result.winning_score <=1


@pytest.mark.parametrize('weights',[(0.4,0.3,0.2),(-0.1,0.5,0.6),
                                    (0.2,0.2,0.7)])
def test_invalid_weights_rejected(weights):
    with pytest.raises(ValueError):
        ScoreCalculator(*weights)


def test_feature_flag_nested_context_restoration():
    assert get_active_feature_flags().enable_knowledge_adjustment
    with use_feature_flags(ACOSFeatureFlags(enable_knowledge_adjustment=False)):
        assert not get_active_feature_flags().enable_knowledge_adjustment
        with use_feature_flags(ACOSFeatureFlags(enable_compatible_action_preservation=False)):
            assert get_active_feature_flags().enable_knowledge_adjustment
            assert not get_active_feature_flags().enable_compatible_action_preservation
        assert not get_active_feature_flags().enable_knowledge_adjustment
    assert get_active_feature_flags()==ACOSFeatureFlags()

"""Legacy smoke check converted to a proper pytest function."""
from agents.pricing_agent import PricingAgent
from reasoning.rule_reasoner import RuleReasoner


def test_pricing_agent_has_valid_lifecycle_interface():
    agent = PricingAgent(RuleReasoner())
    assert agent.agent_name == "PricingAgent"
    assert agent.reasoner is not None
    assert callable(agent.observe)
    assert callable(agent.analyze)
    assert callable(agent.generate_decision)
    assert callable(agent.receive_feedback)

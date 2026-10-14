from typing import Dict, List, Optional

from dataclasses import dataclass, replace
from ablation_execution.feature_flags import is_feature_enabled
from ablation_execution.component_guards import (
    conflict_detection_enabled, negotiation_enabled, mocra_enabled,
)
from models.business_action import BusinessAction

from knowledge.knowledge_advisor import KnowledgeAdvisor
from knowledge.knowledge_base import KnowledgeBase
from knowledge.knowledge_guided_score_calculator import (
    KnowledgeGuidedScoreCalculator,
)
from models.commerce_decision import CommerceDecision
from models.conflict_result import ConflictResult
from models.negotiation_result import NegotiationResult
from negotiation.adaptive_negotiation import AdaptiveNegotiationEngine
from negotiation.conflict_detector import ConflictDetector
from negotiation.mocra import MOCRA, MOCRAResult
from negotiation.score_calculator import ScoreCalculator


@dataclass
class FallbackSelectionResult:
    """Explicit non-MOCRA selector for the without_mocra ablation."""
    winning_decision: CommerceDecision
    rejected_decisions: List[CommerceDecision]
    explanation: List[str]
    selection_method: str = "HIGHEST_CONFIDENCE"


class DecisionManager:
    """
    Collects, compares, negotiates, and resolves CommerceDecision
    proposals submitted to the ACOS Kernel.
    """

    def __init__(self):
        self._pending_decisions: Dict[str, CommerceDecision] = {}
        self._decision_history: List[CommerceDecision] = []

        self._conflict_detector = ConflictDetector()
        self._conflict_results: List[ConflictResult] = []

        knowledge_base = KnowledgeBase(
            storage_path="data/knowledge_base.json",
            auto_load=True,
            auto_save=True,
        )

        knowledge_advisor = KnowledgeAdvisor(
            knowledge_base=knowledge_base,
            minimum_confidence=0.40,
            maximum_adjustment=0.30,
        )

        base_score_calculator = ScoreCalculator()

        knowledge_guided_calculator = (
            KnowledgeGuidedScoreCalculator(
                base_score_calculator=base_score_calculator,
                knowledge_advisor=knowledge_advisor,
            )
        )

        self._mocra = MOCRA(
            score_calculator=knowledge_guided_calculator
        )

        self._latest_mocra_result: Optional[MOCRAResult] = None
        self._latest_fallback_result: Optional[FallbackSelectionResult] = None

        self._negotiation_engine = AdaptiveNegotiationEngine()
        self._latest_negotiation_result: Optional[
            NegotiationResult
        ] = None


    def reset_cycle(self) -> None:
        """Clear per-run state while preserving long-term knowledge/history."""
        self._pending_decisions.clear()
        self._conflict_results = []
        self._latest_mocra_result = None
        self._latest_fallback_result = None
        self._latest_negotiation_result = None

    def add_proposal(
        self,
        decision: CommerceDecision,
    ) -> CommerceDecision:
        """
        Add a new proposal to the pending proposal collection.
        """

        if decision.proposal_id in self._pending_decisions:
            raise ValueError(
                f"Duplicate proposal ID: {decision.proposal_id}"
            )

        decision.negotiation_status = "QUEUED"

        self._pending_decisions[
            decision.proposal_id
        ] = decision

        return decision

    def get_proposal(
        self,
        proposal_id: str,
    ) -> Optional[CommerceDecision]:
        """
        Retrieve one pending proposal by its ID.
        """

        return self._pending_decisions.get(
            proposal_id
        )

    def get_pending_proposals(
        self,
    ) -> List[CommerceDecision]:
        """
        Return all pending proposals.
        """

        return list(
            self._pending_decisions.values()
        )

    def pending_count(
        self,
    ) -> int:
        """
        Return the number of pending proposals.
        """

        return len(
            self._pending_decisions
        )

    def remove_proposal(
        self,
        proposal_id: str,
    ) -> Optional[CommerceDecision]:
        """
        Remove one proposal from the pending collection.
        """

        return self._pending_decisions.pop(
            proposal_id,
            None,
        )

    def mark_completed(
        self,
        proposal_id: str,
        final_status: str = "COMPLETED",
    ) -> CommerceDecision:
        """
        Move a pending proposal into decision history.
        """

        decision = self.remove_proposal(
            proposal_id
        )

        if decision is None:
            raise KeyError(
                f"Proposal not found: {proposal_id}"
            )

        decision.negotiation_status = final_status

        self._decision_history.append(
            decision
        )

        return decision

    def get_history(
        self,
    ) -> List[CommerceDecision]:
        """
        Return completed decision history.
        """

        return list(
            self._decision_history
        )

    def detect_conflicts(
        self,
    ) -> List[ConflictResult]:
        """
        Compare every pending proposal pair exactly once.
        """

        self._conflict_results = []
        if not conflict_detection_enabled():
            return []

        proposals = self.get_pending_proposals()

        for first_index in range(
            len(proposals)
        ):
            for second_index in range(
                first_index + 1,
                len(proposals),
            ):
                result = (
                    self._conflict_detector.compare(
                        proposals[first_index],
                        proposals[second_index],
                    )
                )

                self._conflict_results.append(
                    result
                )

        return list(
            self._conflict_results
        )

    def get_conflict_results(
        self,
    ) -> List[ConflictResult]:
        """
        Return the latest conflict-detection results.
        """

        return list(
            self._conflict_results
        )

    def has_negotiation_required(
        self,
    ) -> bool:
        """
        Return True when at least one detected conflict
        requires negotiation.
        """

        for result in self._conflict_results:
            if result.requires_negotiation:
                return True

        return False

    def negotiate_pending_proposals(
        self,
    ) -> Optional[NegotiationResult]:
        """
        Negotiate only explicit price-related proposals that belong
        to a detected conflict. Cross-domain actions are preserved
        for the coordinated plan and are not forced into price units.
        """

        if not negotiation_enabled():
            self._latest_negotiation_result = None
            return None

        conflict_proposal_ids = {
            proposal_id
            for result in self._conflict_results
            if result.requires_negotiation
            for proposal_id in result.proposal_ids
        }

        proposals = [
            proposal
            for proposal in self.get_pending_proposals()
            if proposal.proposal_id in conflict_proposal_ids
            and self._negotiation_engine.is_price_related(proposal)
        ]

        if len(proposals) < 2:
            self._latest_negotiation_result = None
            return None

        self._latest_negotiation_result = (
            self._negotiation_engine.negotiate(proposals)
        )
        return self._latest_negotiation_result

    def get_latest_negotiation_result(
        self,
    ) -> Optional[NegotiationResult]:
        """
        Return the most recent negotiation result.
        """

        return self._latest_negotiation_result

    def resolve_pending_proposals(
        self,
    ) -> Optional[MOCRAResult]:
        """
        Resolve pending proposals using MOCRA.
        """

        proposals = self.get_pending_proposals()

        if not proposals:
            raise ValueError(
                "No pending proposals are available."
            )

        if not mocra_enabled():
            # Non-MOCRA selector: no hidden call to MOCRA/score calculator.
            winner = max(
                proposals,
                key=lambda p: (p.confidence, -p.risk,
                               p.business_action.priority, p.agent_id),
            )
            self._latest_mocra_result = None
            self._latest_fallback_result = FallbackSelectionResult(
                winning_decision=winner,
                rejected_decisions=[p for p in proposals if p is not winner],
                explanation=["Highest-confidence selection; MOCRA disabled."],
            )
            return None

        self._latest_fallback_result = None
        self._latest_mocra_result = self._mocra.resolve(proposals)
        return self._latest_mocra_result

    def get_latest_mocra_result(
        self,
    ) -> Optional[MOCRAResult]:
        """
        Return the most recent MOCRA result.
        """

        return self._latest_mocra_result

    @staticmethod
    def _plan_item(proposal: CommerceDecision, *, action: BusinessAction | None = None, source: str = "PROPOSAL") -> dict:
        return {
            "agent_id": proposal.agent_id,
            "goal": proposal.goal,
            "business_action": action or proposal.business_action,
            "confidence": proposal.confidence,
            "risk": proposal.risk,
            "proposal_id": proposal.proposal_id,
            "source": source,
        }

    @staticmethod
    def _normalized_inventory_action(proposal: CommerceDecision) -> BusinessAction:
        """A negotiated price supersedes price advice embedded in inventory metadata.

        Preserve the actual inventory operation without mutating the proposal
        retained in the audit trail. Do not execute advisory pricing twice.
        """
        action = proposal.business_action
        if action.action_type == "PRICE_CHANGE":
            return action
        metadata = dict(action.metadata or {})
        if "recommended_price_operation" not in metadata:
            return action
        metadata["superseded_price_advice"] = {
            "operation": metadata.pop("recommended_price_operation"),
            "value": metadata.pop("recommended_price_value", None),
        }
        return replace(action, metadata=metadata)

    def _build_coordinated_plan(self, winner: CommerceDecision) -> tuple[list[dict], list[dict]]:
        """Construct one executable price action plus compatible domain actions.

        All original agent proposals remain available separately in the run's
        ``proposals`` field. ``coordinated_actions`` is an *action plan*, not a
        dump of all submitted/rejected proposals.
        """
        proposals = self.get_pending_proposals()
        negotiation = self._latest_negotiation_result
        agreed = bool(negotiation and negotiation.agreement_reached)
        excluded: list[dict] = []
        selected: list[tuple[CommerceDecision, BusinessAction, str]] = []

        if agreed:
            synthesized = BusinessAction(
                agent_id="ACNP",
                action_type="PRICE_CHANGE",
                operation=negotiation.final_operation,
                target=negotiation.target,
                value=negotiation.final_value,
                unit=negotiation.unit,
                confidence=winner.confidence,
                risk=winner.risk,
                priority=winner.business_action.priority,
                rationale="Agreement calculated by the adaptive negotiation engine.",
                metadata={
                    "negotiation_id": negotiation.negotiation_id,
                    "participant_agents": list(negotiation.participant_agents),
                },
            )
            agreement_proposal = CommerceDecision(
                agent_id="ACNP",
                goal="Apply agreed price adjustment",
                business_action=synthesized,
                confidence=winner.confidence,
                risk=winner.risk,
                evidence=list(negotiation.explanation),
            )
            selected.append((agreement_proposal, synthesized, "NEGOTIATED_AGREEMENT"))
            # A negotiated price replaces every original independent price action.
            candidates = [p for p in proposals if p.business_action.action_type != "PRICE_CHANGE"]
            for proposal in proposals:
                if proposal.business_action.action_type == "PRICE_CHANGE":
                    excluded.append({"proposal_id": proposal.proposal_id,
                                     "reason": "SUPERSEDED_BY_NEGOTIATION"})
        else:
            selected.append((winner, winner.business_action, "PRIMARY"))
            candidates = [p for p in proposals if p is not winner]

        # One-factor-at-a-time preservation ablation: keep the primary or
        # negotiated action, but exclude otherwise-compatible supporting actions.
        if not is_feature_enabled("enable_compatible_action_preservation"):
            for proposal in candidates:
                excluded.append({"proposal_id": proposal.proposal_id,
                                 "reason": "PRESERVATION_DISABLED_BY_ABLATION"})
            return [self._plan_item(proposal, action=action, source=source)
                    for proposal, action, source in selected], excluded

        for proposal in candidates:
            if not conflict_detection_enabled():
                excluded.append({"proposal_id": proposal.proposal_id,
                                 "reason": "UNVERIFIED_WITHOUT_CONFLICT_DETECTION"})
                continue
            action = (self._normalized_inventory_action(proposal)
                      if agreed else proposal.business_action)
            # Only one operation per target and action domain. Multiple price
            # proposals cannot be executed simultaneously, even when direction agrees.
            if any(action.target == existing.target and action.action_type == existing.action_type
                   for _, existing, _ in selected):
                excluded.append({"proposal_id": proposal.proposal_id,
                                 "reason": "DUPLICATE_ACTION_DOMAIN"})
                continue
            candidate = replace(proposal, business_action=action)
            if any(self._conflict_detector.compare(
                candidate, replace(existing_proposal, business_action=existing_action)
            ).conflict_type in {"SOFT_CONFLICT", "HARD_CONFLICT"}
                   for existing_proposal, existing_action, _ in selected):
                excluded.append({"proposal_id": proposal.proposal_id,
                                 "reason": "CONFLICTS_WITH_SELECTED_PLAN"})
                continue
            selected.append((proposal, action, "COMPATIBLE"))

        return [self._plan_item(proposal, action=action, source=source)
                for proposal, action, source in selected], excluded

    def make_final_decision(self) -> dict:
        """Create one conflict-screened plan, preserving original proposals separately."""
        if self._latest_mocra_result is None and self._latest_fallback_result is None:
            self.resolve_pending_proposals()

        selection = self._latest_mocra_result or self._latest_fallback_result
        if selection is None:
            raise RuntimeError("No decision-selection result is available.")
        coordinated_actions, excluded_actions = self._build_coordinated_plan(
            selection.winning_decision
        )
        negotiation = self._latest_negotiation_result
        if negotiation is not None and negotiation.agreement_reached:
            decision_type = "NEGOTIATED"
            result = negotiation
        elif self._latest_fallback_result is not None:
            decision_type = "FALLBACK_HIGHEST_CONFIDENCE"
            result = self._latest_fallback_result
        else:
            decision_type = "MOCRA"
            result = self._latest_mocra_result

        return {
            "decision_type": decision_type,
            "result": result,
            "coordinated_actions": coordinated_actions,
            "excluded_actions": excluded_actions,
            "mocra_result": self._latest_mocra_result,
            "selection_method": (
                "MOCRA" if self._latest_mocra_result is not None
                else "HIGHEST_CONFIDENCE"
            ),
        }

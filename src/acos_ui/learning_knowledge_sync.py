from __future__ import annotations

from typing import Any

from knowledge.knowledge_base import KnowledgeBase
from models.knowledge_entry import KnowledgeEntry

from .learning_store import PersistentLearningStore


class LearningKnowledgeSynchronizer:
    """
    Converts sufficiently supported persistent outcome history into the
    knowledge types already consumed by KnowledgeAdvisor and MOCRA.

    This closes the loop:
        outcome -> persistent store -> knowledge base -> future MOCRA score
    """

    MINIMUM_EXPERIENCES = 3
    MINIMUM_ABSOLUTE_REWARD = 0.05

    def __init__(
        self,
        store: PersistentLearningStore,
        knowledge_base: KnowledgeBase | None = None,
    ) -> None:
        self.store = store
        self.knowledge_base = (
            knowledge_base if knowledge_base is not None else KnowledgeBase(
                storage_path="data/knowledge_base.json",
                auto_load=True,
                auto_save=True,
            )
        )

    def synchronize(self) -> list[KnowledgeEntry]:
        entries: list[KnowledgeEntry] = []

        for stats in self.store.agent_statistics():
            if not self._supported(stats):
                continue

            reward = float(stats["average_reward"])
            positive = reward > 0
            entries.append(
                KnowledgeEntry(
                    knowledge_type=(
                        "AGENT_WEIGHT_INCREASE"
                        if positive
                        else "AGENT_WEIGHT_REDUCTION"
                    ),
                    target=str(stats["agent"]),
                    statement=(
                        f"{stats['agent']} has an average observed reward "
                        f"of {reward:.4f} across "
                        f"{stats['decision_count']} evaluated outcomes."
                    ),
                    confidence=self._confidence(
                        int(stats["decision_count"]),
                        abs(reward),
                    ),
                    expected_benefit=reward,
                    priority=self._priority(
                        int(stats["decision_count"]),
                        abs(reward),
                    ),
                    evidence=dict(stats),
                    source="PHASE_3B_OUTCOME_FEEDBACK",
                )
            )

        for stats in self.store.operation_statistics():
            if not self._supported(stats):
                continue

            reward = float(stats["average_reward"])
            positive = reward > 0
            entries.append(
                KnowledgeEntry(
                    knowledge_type=(
                        "OPERATION_PREFERENCE"
                        if positive
                        else "OPERATION_AVOIDANCE"
                    ),
                    target=str(stats["operation"]).upper(),
                    statement=(
                        f"Operation {stats['operation']} has an average "
                        f"observed reward of {reward:.4f} across "
                        f"{stats['decision_count']} evaluated outcomes."
                    ),
                    confidence=self._confidence(
                        int(stats["decision_count"]),
                        abs(reward),
                    ),
                    expected_benefit=reward,
                    priority=self._priority(
                        int(stats["decision_count"]),
                        abs(reward),
                    ),
                    evidence=dict(stats),
                    source="PHASE_3B_OUTCOME_FEEDBACK",
                )
            )

        # Entries are computed from cumulative store aggregates. Repeated
        # synchronization is NOT independent evidence and must never call
        # reinforce_duplicates=True; that would multiply-count old feedback.
        # Also deactivate aggregate signals that are no longer supported, or
        # whose direction changed after receiving later observations.
        by_key = {entry.unique_key: entry for entry in entries}
        changed = False
        for prior in self.knowledge_base.get_all():
            if prior.source != "PHASE_3B_OUTCOME_FEEDBACK":
                continue
            should_be_active = prior.unique_key in by_key
            if prior.is_active != should_be_active:
                prior.is_active = should_be_active
                changed = True

        refreshed: list[KnowledgeEntry] = []
        for entry in entries:
            prior = self.knowledge_base.get_by_unique_key(entry.unique_key)
            if prior is None:
                self.knowledge_base.add(entry, reinforce_duplicates=False)
                refreshed.append(entry)
                changed = True
                continue
            # Replace the previous cumulative aggregate with the updated
            # estimate, rather than falsely reinforcing prior observations.
            updates = (
                ("statement", entry.statement),
                ("confidence", entry.confidence),
                ("expected_benefit", entry.expected_benefit),
                ("priority", entry.priority),
                ("evidence", dict(entry.evidence)),
                ("is_active", True),
            )
            for name, value in updates:
                if getattr(prior, name) != value:
                    setattr(prior, name, value)
                    changed = True
            refreshed.append(prior)

        if changed and self.knowledge_base.auto_save:
            self.knowledge_base.save()
        return refreshed

    def status(self) -> dict[str, Any]:
        return {
            "minimum_experiences": self.MINIMUM_EXPERIENCES,
            "minimum_absolute_reward": self.MINIMUM_ABSOLUTE_REWARD,
            "agent_candidates": len(
                self.store.agent_statistics()
            ),
            "operation_candidates": len(
                self.store.operation_statistics()
            ),
        }

    def _supported(self, stats: dict[str, Any]) -> bool:
        return (
            int(stats["decision_count"])
            >= self.MINIMUM_EXPERIENCES
            and abs(float(stats["average_reward"]))
            >= self.MINIMUM_ABSOLUTE_REWARD
        )

    @staticmethod
    def _confidence(
        count: int,
        absolute_reward: float,
    ) -> float:
        return round(
            min(
                0.95,
                0.40
                + min(count, 10) * 0.04
                + min(absolute_reward, 1.0) * 0.20,
            ),
            4,
        )

    @staticmethod
    def _priority(
        count: int,
        absolute_reward: float,
    ) -> str:
        if count >= 8 and absolute_reward >= 0.25:
            return "CRITICAL"
        if count >= 5 or absolute_reward >= 0.15:
            return "HIGH"
        return "MEDIUM"

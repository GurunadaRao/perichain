from __future__ import annotations

from enum import Enum

from perichain.domain.common.exceptions import InvalidStateTransitionException


class ContractState(str, Enum):
    """Contract lifecycle states.

    The roadmap path (DRAFT -> OFFERED -> ACCEPTED -> IN_TRANSIT ->
    FULFILLED/BREACHED/CANCELLED) is the canonical flow. The earlier operational
    states are retained so historical contracts and existing integrations keep a
    deterministic transition surface; they are reachable through explicit edges.
    """

    DRAFT = "DRAFT"
    NEGOTIATING = "NEGOTIATING"
    OFFERED = "OFFERED"
    ACCEPTED = "ACCEPTED"
    ACTIVE = "ACTIVE"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    FULFILLED = "FULFILLED"
    BREACHED = "BREACHED"
    SETTLED = "SETTLED"
    DISPUTED = "DISPUTED"
    RESOLVED = "RESOLVED"
    CANCELLED = "CANCELLED"


# Valid transitions mapping per FR-CON-003 and Research Module 2 (Section 4.1).
# Every legacy edge from the original state machine is preserved; the new roadmap
# path is additive so existing contracts and tests remain valid.
VALID_CONTRACT_TRANSITIONS: dict[ContractState, frozenset[ContractState]] = {
    ContractState.DRAFT: frozenset(
        {ContractState.NEGOTIATING, ContractState.OFFERED, ContractState.ACTIVE, ContractState.CANCELLED}
    ),
    ContractState.NEGOTIATING: frozenset(
        {
            ContractState.NEGOTIATING,
            ContractState.OFFERED,
            ContractState.ACCEPTED,
            ContractState.ACTIVE,
            ContractState.CANCELLED,
        }
    ),
    ContractState.OFFERED: frozenset(
        {ContractState.NEGOTIATING, ContractState.ACCEPTED, ContractState.CANCELLED}
    ),
    ContractState.ACCEPTED: frozenset(
        {ContractState.IN_TRANSIT, ContractState.BREACHED, ContractState.CANCELLED}
    ),
    ContractState.ACTIVE: frozenset({ContractState.IN_TRANSIT, ContractState.CANCELLED}),
    ContractState.IN_TRANSIT: frozenset(
        {ContractState.DELIVERED, ContractState.FULFILLED, ContractState.BREACHED, ContractState.DISPUTED}
    ),
    ContractState.DELIVERED: frozenset(
        {ContractState.SETTLED, ContractState.FULFILLED, ContractState.DISPUTED}
    ),
    ContractState.DISPUTED: frozenset(
        {ContractState.RESOLVED, ContractState.CANCELLED, ContractState.FULFILLED, ContractState.BREACHED}
    ),
    ContractState.RESOLVED: frozenset({ContractState.SETTLED}),
    ContractState.FULFILLED: frozenset({ContractState.SETTLED}),  # SETTLED once both confirm payment
    ContractState.BREACHED: frozenset(),  # Terminal state
    ContractState.SETTLED: frozenset(),  # Terminal state
    ContractState.CANCELLED: frozenset(),  # Terminal state
}

TERMINAL_CONTRACT_STATES: frozenset[ContractState] = frozenset(
    state for state, targets in VALID_CONTRACT_TRANSITIONS.items() if not targets
)


class ContractStateMachine:
    """Enforces deterministic, rigorous lifecycle transitions for contracts."""

    @staticmethod
    def validate_transition(current_state: ContractState, new_state: ContractState) -> None:
        allowed_targets = VALID_CONTRACT_TRANSITIONS.get(current_state, frozenset())
        if new_state not in allowed_targets:
            raise InvalidStateTransitionException(
                entity_name="Contract",
                current_state=current_state.value,
                attempted_state=new_state.value,
            )

    @staticmethod
    def is_terminal(state: ContractState) -> bool:
        return state in TERMINAL_CONTRACT_STATES

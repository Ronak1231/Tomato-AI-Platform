"""In-memory stand-ins, so that unit tests need no PostgreSQL."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from gateway.usage import (
    AttemptRecord,
    BudgetReservationResult,
    Outcome,
    ProviderModelUsage,
    RequestRecord,
    UsageSummary,
)


@dataclass
class _MemoryReservation:
    team_id: uuid.UUID
    budget_month: date
    reserved_inr: Decimal
    reserved_tokens: int
    status: str
    expires_at: datetime


class MemoryLedger:
    def __init__(self) -> None:
        self.requests: dict[uuid.UUID, RequestRecord] = {}
        self.request_statuses: dict[uuid.UUID, str] = {}
        self.attempts: dict[uuid.UUID, AttemptRecord] = {}
        self.statuses: dict[uuid.UUID, str] = {}
        self.outcomes: dict[uuid.UUID, Outcome] = {}
        self.reservations: dict[uuid.UUID, _MemoryReservation] = {}
        self.team_budgets: dict[uuid.UUID, tuple[Decimal | None, int | None]] = {}
        self.fail_on: str | None = None

    def set_team_budget(
        self,
        team_id: uuid.UUID,
        budget_inr: Decimal | None = None,
        token_budget: int | None = None,
    ) -> None:
        self.team_budgets[team_id] = (budget_inr, token_budget)

    def _check(self, operation: str) -> None:
        if self.fail_on == operation:
            raise OSError("ledger-host.internal refused")

    async def create_request(self, record: RequestRecord) -> None:
        self._check("create_request")
        self.requests[record.id] = record
        self.request_statuses[record.id] = "in_progress"

    async def reserve_attempt(self, attempt: AttemptRecord) -> None:
        self._check("reserve_attempt")
        # Mirror PostgreSQL uq_usage_attempts_number (request_id, attempt_number) constraint.
        for existing in self.attempts.values():
            if (
                existing.request_id == attempt.request_id
                and existing.attempt_number == attempt.attempt_number
            ):
                raise ValueError(
                    f"duplicate attempt_number {attempt.attempt_number} "
                    f"for request {attempt.request_id}"
                )
        self.attempts[attempt.id] = attempt
        self.statuses[attempt.id] = "reserved"

    async def mark_dispatched(self, attempt_id: uuid.UUID) -> bool:
        self._check("mark_dispatched")
        if self.statuses.get(attempt_id) != "reserved":
            return False
        self.statuses[attempt_id] = "dispatched"
        return True

    async def finish_attempt(self, attempt_id: uuid.UUID, outcome: Outcome) -> bool:
        self._check("finish_attempt")
        if self.statuses.get(attempt_id) not in ("reserved", "dispatched"):
            return False
        self.statuses[attempt_id] = outcome.status
        self.outcomes[attempt_id] = outcome
        return True

    async def finish_request(
        self, request_id: uuid.UUID, status: str, trace: dict[str, Any] | None = None
    ) -> None:
        self._check("finish_request")
        if self.request_statuses.get(request_id) == "in_progress":
            self.request_statuses[request_id] = status

    async def reserve_budget(
        self,
        request_id: uuid.UUID,
        team_id: uuid.UUID,
        month: date,
        reserved_inr: Decimal,
        reserved_tokens: int,
        expires_at: datetime,
    ) -> BudgetReservationResult:
        self._check("reserve_budget")
        now = datetime.now(UTC)
        for res in self.reservations.values():
            if res.team_id == team_id and res.status == "active" and res.expires_at < now:
                res.status = "expired"
        budget_inr, token_budget = self.team_budgets.get(team_id, (None, None))
        if budget_inr is None and token_budget is None:
            return BudgetReservationResult(allowed=True)
        spent_inr = sum(
            (
                o.cost_inr or Decimal(0)
                for a, o in self.results()
                if a.team_id == team_id and a.budget_month == month
            ),
            Decimal(0),
        )
        spent_tokens = sum(
            (o.tokens.total if o.tokens else 0)
            for a, o in self.results()
            if a.team_id == team_id and a.budget_month == month
        )
        active_inr = sum(
            (
                r.reserved_inr
                for r in self.reservations.values()
                if r.team_id == team_id and r.budget_month == month and r.status == "active"
            ),
            Decimal(0),
        )
        active_tokens = sum(
            r.reserved_tokens
            for r in self.reservations.values()
            if r.team_id == team_id and r.budget_month == month and r.status == "active"
        )
        if budget_inr is not None and (
            budget_inr <= 0 or spent_inr + active_inr + reserved_inr > budget_inr
        ):
            return BudgetReservationResult(
                allowed=False,
                reason="inr_budget_exceeded",
                spent_inr=spent_inr,
                reserved_inr=active_inr,
                budget_inr=budget_inr,
            )
        if token_budget is not None and (
            token_budget <= 0 or spent_tokens + active_tokens + reserved_tokens > token_budget
        ):
            return BudgetReservationResult(
                allowed=False,
                reason="token_budget_exceeded",
                spent_tokens=spent_tokens,
                reserved_tokens=active_tokens,
                token_budget=token_budget,
            )
        self.reservations[request_id] = _MemoryReservation(
            team_id, month, reserved_inr, reserved_tokens, "active", expires_at
        )
        return BudgetReservationResult(
            allowed=True,
            spent_inr=spent_inr,
            reserved_inr=active_inr + reserved_inr,
            budget_inr=budget_inr,
            spent_tokens=spent_tokens,
            reserved_tokens=active_tokens + reserved_tokens,
            token_budget=token_budget,
        )

    async def settle_budget(self, request_id: uuid.UUID, status: str = "settled") -> None:
        self._check("settle_budget")
        res = self.reservations.get(request_id)
        if res is not None and res.status == "active":
            res.status = status

    async def team_usage_summary(self, team_id: uuid.UUID, month: date) -> UsageSummary:
        self._check("team_usage_summary")
        budget_inr, token_budget = self.team_budgets.get(team_id, (None, None))
        reqs = [r for r in self.requests.values() if r.team_id == team_id]
        succeeded = sum(1 for r in reqs if self.request_statuses.get(r.id) == "succeeded")
        failed = sum(1 for r in reqs if self.request_statuses.get(r.id) == "failed")
        in_tok = out_tok = tot_tok = 0
        actual_inr = est_inr = Decimal(0)
        grouped: dict[tuple[str, str], list[int | Decimal]] = {}
        for att, out in self.results():
            if att.team_id != team_id or att.budget_month != month:
                continue
            key = (att.provider, att.model)
            bucket = grouped.setdefault(key, [0, 0, 0, 0, Decimal(0)])
            bucket[0] = int(bucket[0]) + 1
            if out.tokens:
                in_tok += out.tokens.input
                out_tok += out.tokens.output
                tot_tok += out.tokens.total
                bucket[1] = int(bucket[1]) + out.tokens.input
                bucket[2] = int(bucket[2]) + out.tokens.output
                bucket[3] = int(bucket[3]) + out.tokens.total
            if out.cost_inr is not None:
                if out.cost_basis == "provider_usage":
                    actual_inr += out.cost_inr
                elif out.cost_basis == "estimated":
                    est_inr += out.cost_inr
                bucket[4] = Decimal(bucket[4]) + out.cost_inr
        total_inr = actual_inr + est_inr
        res_inr = sum(
            (
                r.reserved_inr
                for r in self.reservations.values()
                if r.team_id == team_id and r.budget_month == month and r.status == "active"
            ),
            Decimal(0),
        )
        res_tok = sum(
            r.reserved_tokens
            for r in self.reservations.values()
            if r.team_id == team_id and r.budget_month == month and r.status == "active"
        )
        return UsageSummary(
            team_id=team_id,
            budget_month=month,
            currency="INR",
            total_requests=len(reqs),
            succeeded_requests=succeeded,
            failed_requests=failed,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            actual_cost_inr=actual_inr,
            estimated_cost_inr=est_inr,
            total_cost_inr=total_inr,
            reserved_inr=res_inr,
            reserved_tokens=res_tok,
            budget_inr=budget_inr,
            remaining_budget_inr=(
                max(Decimal(0), budget_inr - total_inr - res_inr)
                if budget_inr is not None
                else None
            ),
            token_budget=token_budget,
            remaining_tokens=(
                max(0, token_budget - tot_tok - res_tok) if token_budget is not None else None
            ),
            breakdown=[
                ProviderModelUsage(
                    provider=p,
                    model=m,
                    requests=int(v[0]),
                    input_tokens=int(v[1]),
                    output_tokens=int(v[2]),
                    total_tokens=int(v[3]),
                    cost_inr=Decimal(v[4]),
                )
                for (p, m), v in grouped.items()
            ],
        )

    def results(self) -> list[tuple[AttemptRecord, Outcome]]:
        """Finished attempts in the order they were made."""
        return [(a, self.outcomes[i]) for i, a in self.attempts.items() if i in self.outcomes]

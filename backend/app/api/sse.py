"""SSE short-lived single-use ticket endpoint."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.security import sse_ticket_manager
from app.deps import get_current_user
from app.models import User
from app.schemas.auth import SseTicketResponse

router = APIRouter(prefix="/sse", tags=["sse"])


@router.post("/ticket", response_model=SseTicketResponse, operation_id="issueSseTicket")
def issue_sse_ticket(user: User = Depends(get_current_user)) -> SseTicketResponse:
    ticket, ttl = sse_ticket_manager.issue(
        user.id,
        user.role,
        int(user.token_version or 1),
    )
    return SseTicketResponse(ticket=ticket, expires_in=ttl)

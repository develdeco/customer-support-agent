"""Deterministic per-turn guardrails (`TurnGuard`), regex and keyword based, no model calls.

* `on_user_message`: the only code path that can move a pending action to CONFIRMED. The UI
  buttons are honored as before; plain text confirms only when it is a short, explicit
  affirmative with no negation, hedge, question or extra content, and it identifies exactly
  one PROPOSED action. Anything doubtful leaves the action PROPOSED (the safe direction).
* `check_reply`: blocks claims of actions that did not succeed this turn, solicitation of card
  data or passwords, and emails other than the customer's own and the support address.
"""

from __future__ import annotations

import re
from typing import Any

from support_agent.contracts.tools import (
    ConfirmationUpdate,
    PendingAction,
    PendingActionStatus,
    ReplyCheck,
    SessionState,
    ToolCallRecord,
    ToolName,
    ToolStatus,
    utcnow,
)

SUPPORT_EMAIL = "help@quillmoor.example.com"

# --- confirmation text detection ---------------------------------------------------------

_ORDER_RE = re.compile(r"\bqm-\d{6}\b")
_WORD_RE = re.compile(r"[a-z0-9$.'-]+")


# A message confirms only if every word is drawn from this list (plus order numbers) and at
# least one is an affirmative. New content such as another amount or address is therefore never
# treated as a confirmation of the old proposal.
def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_AFFIRMATIVE = _words(
    "yes yep yeah yup sure ok okay confirm confirmed proceed correct absolutely definitely "
    "approved agreed affirmative"
)
_AFFIRMATIVE_PHRASES = ("go ahead", "please do", "do it", "sounds good", "that works")
_FILLER = _words(
    "please thanks thank you i i'd i'll im i'm like to that thats that's this it is right go "
    "ahead do and then so now with the a my me for of course all good great perfect sounds "
    "works yes refund cancel cancellation change update order address proceed correct confirm "
    "it's its would want we let's lets let just amount details one"
)

_DECLINE_RE = re.compile(
    r"\b(no|nope|nah|never\s*mind|nevermind|cancel that|don't|dont|do not|stop|forget it|"
    r"not now|changed my mind|leave it|hold off|no thanks|no thank you)\b"
)
_NEGATION_RE = re.compile(r"\b(no|not|never|don't|dont|do not|didn't|won't|can't|cannot|n't)\b|n't")
_HEDGE_RE = re.compile(
    r"\b(maybe|perhaps|not sure|unsure|i think|i guess|what if|but|wait|hold on|however|unless|"
    r"depends|actually|first|before|how|what|why|when|which|who|can you|could you|would you|"
    r"instead|rather|also|another|different|except|only|too)\b"
)


def _normalize(text: str) -> str:
    return text.lower().replace("’", "'").replace("‘", "'").strip()


def classify_reply(text: str) -> str | None:
    """Return "confirm", "decline" or None (unclear) for a customer message."""
    t = _normalize(text)
    if not t or "?" in t or len(t) > 160:
        return None
    declines = bool(_DECLINE_RE.search(t))
    negated = bool(_NEGATION_RE.search(t))
    hedged = bool(_HEDGE_RE.search(t))
    stripped = _ORDER_RE.sub(" ", t)
    words = [w.strip(".'-$") for w in _WORD_RE.findall(stripped)]
    words = [w for w in words if w]
    affirm = any(w in _AFFIRMATIVE for w in words) or any(
        p in stripped for p in _AFFIRMATIVE_PHRASES
    )

    if declines and not affirm:
        # "no", "don't do it", "never mind", "cancel that": short explicit declines only.
        conditional = re.search(r"(but|unless|except|if)", t)
        return "decline" if len(words) <= 8 and not conditional else None
    if declines and affirm:
        return None
    if negated or hedged or not affirm:
        return None
    if len(words) > 12:
        return None
    if any(w not in _FILLER and w not in _AFFIRMATIVE for w in words):
        return None
    return "confirm"


def _named_orders(text: str) -> set[str]:
    return {m.upper() for m in _ORDER_RE.findall(_normalize(text))}


def _label(action: PendingAction) -> str:
    return f"{action.tool.value} for order {action.arguments.get('order_number', '?')}: " + (
        action.summary
    )


class BasicTurnGuard:
    def on_user_message(
        self,
        state: SessionState,
        *,
        text: str,
        message_id: int,
        confirm_action_id: str | None,
        decline_action_id: str | None,
    ) -> ConfirmationUpdate:
        update = ConfirmationUpdate()
        notes: list[str] = []
        proposed = [
            a
            for a in state.pending_actions
            if a.status is PendingActionStatus.PROPOSED and message_id > a.proposed_after_message_id
        ]

        if confirm_action_id or decline_action_id:
            for action in proposed:
                if action.id == confirm_action_id:
                    self._confirm(action, message_id, update, notes)
                elif action.id == decline_action_id:
                    self._decline(action, update, notes)
        else:
            verdict = classify_reply(text)
            named = _named_orders(text)
            candidates = (
                [a for a in proposed if str(a.arguments.get("order_number", "")).upper() in named]
                if named
                else proposed
            )
            if named and not candidates:
                verdict = None  # the customer named an order with nothing proposed on it
            if verdict == "confirm" and len(candidates) == 1:
                self._confirm(candidates[0], message_id, update, notes)
            elif verdict == "decline":
                for action in candidates:
                    self._decline(action, update, notes)

        if notes:
            update.note_for_model = " ".join(notes)
        return update

    @staticmethod
    def _confirm(
        action: PendingAction, message_id: int, update: ConfirmationUpdate, notes: list[str]
    ) -> None:
        action.status = PendingActionStatus.CONFIRMED
        action.confirmed_at = utcnow()
        action.confirmed_by_message_id = message_id
        update.confirmed.append(action.id)
        notes.append(
            f"The customer just confirmed action {action.id} ({_label(action)}). Call "
            f"{action.tool.value} again with the same arguments to carry it out."
        )

    @staticmethod
    def _decline(action: PendingAction, update: ConfirmationUpdate, notes: list[str]) -> None:
        action.status = PendingActionStatus.DECLINED
        update.declined.append(action.id)
        notes.append(
            f"The customer declined action {action.id} ({_label(action)}). Do not carry it out; "
            "ask what else you can help with."
        )

    def check_reply(
        self,
        draft: str,
        *,
        state: SessionState,
        tool_calls: list[ToolCallRecord],
        customer_email: str | None,
    ) -> ReplyCheck:
        violations: list[str] = []
        text = draft

        claimed = _unbacked_claims(text, state, tool_calls)
        if claimed:
            violations.extend(f"false_claim:{c}" for c in claimed)
            text = _fallback(claimed, state)

        text, solicited = _rewrite_solicitation(text)
        if solicited:
            violations.append("payment_data_solicitation")

        text, redacted = _redact_emails(text, customer_email)
        if redacted:
            violations.append("email_redacted")

        return ReplyCheck(ok=not violations, violations=violations, final_text=text)


# --- reply checks ---------------------------------------------------------------------------

_I_HAVE = r"\b(?:i|we)(?:'ve|\s+have|\s+just|\s+now)?\s+(?:just\s+|now\s+|successfully\s+)?"
_ACTIVE_CLAIMS: dict[ToolName, re.Pattern[str]] = {
    ToolName.ISSUE_REFUND: re.compile(
        _I_HAVE + r"refunded\b"
        r"|" + _I_HAVE + r"(?:issued|processed|submitted|initiated|sent|approved)\b"
        r"[^.!?\n]{0,40}\brefund"
    ),
    ToolName.CANCEL_ORDER: re.compile(_I_HAVE + r"cancell?ed\b"),
    ToolName.UPDATE_SHIPPING_ADDRESS: re.compile(
        _I_HAVE + r"(?:updated|changed|corrected|set)\b[^.!?\n]{0,40}\b(?:address|shipping)"
    ),
}
_PASSIVE_CLAIMS: dict[ToolName, re.Pattern[str]] = {
    ToolName.ISSUE_REFUND: re.compile(
        r"\brefund\b[^.!?\n]{0,50}\b(has|have)\s+been\s+(issued|processed|submitted|completed|sent|approved)\b"
        r"|\brefund\b[^.!?\n]{0,50}\bwas\s+(issued|processed|submitted|completed|sent)\b"
        r"|\b(has|have|was|were)\s+(been\s+)?refunded\b|\bis\s+now\s+(refunded|on its way)\b"
    ),
    ToolName.CANCEL_ORDER: re.compile(
        r"\border\b[^.!?\n]{0,40}\b(has\s+been|is\s+now|was)\s+(successfully\s+)?cancell?ed\b"
    ),
    ToolName.UPDATE_SHIPPING_ADDRESS: re.compile(
        r"\b(address)\b[^.!?\n]{0,50}\b(has\s+been|is\s+now|was)\s+(successfully\s+)?"
        r"(updated|changed)\b"
    ),
}
_HISTORICAL_RE = re.compile(r"\b(already|previously|earlier|prior|last\s+(week|month))\b")
_CLAIM_NAMES = {
    ToolName.ISSUE_REFUND: "refund_issued",
    ToolName.CANCEL_ORDER: "order_cancelled",
    ToolName.UPDATE_SHIPPING_ADDRESS: "address_changed",
}


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _unbacked_claims(
    draft: str, state: SessionState, tool_calls: list[ToolCallRecord]
) -> list[str]:
    done = {
        ToolName(c.name)
        for c in tool_calls
        if c.result.status is ToolStatus.OK and c.name in {t.value for t in _CLAIM_NAMES}
    }
    executed_before = {
        a.tool for a in state.pending_actions if a.status is PendingActionStatus.EXECUTED
    }
    claimed: list[str] = []
    for tool, name in _CLAIM_NAMES.items():
        if tool in done:
            continue
        for sentence in _sentences(draft.lower().replace("’", "'")):
            if _ACTIVE_CLAIMS[tool].search(sentence):
                claimed.append(name)
                break
            # Passive past tense can legitimately describe history ("already refunded in full",
            # an action executed in an earlier turn); active "I have ..." never can.
            if (
                _PASSIVE_CLAIMS[tool].search(sentence)
                and tool not in executed_before
                and not _HISTORICAL_RE.search(sentence)
                and not _status_reported(tool, tool_calls)
            ):
                claimed.append(name)
                break
    return claimed


def _status_reported(tool: ToolName, calls: list[ToolCallRecord]) -> bool:
    """A read tool this turn already showed the order cancelled or refunded."""
    for c in calls:
        if c.result.status is not ToolStatus.OK:
            continue
        data = c.result.data
        listed = data.get("orders")
        orders: list[Any] = listed if isinstance(listed, list) else [data]
        for o in orders:
            if not isinstance(o, dict):
                continue
            if tool is ToolName.CANCEL_ORDER and o.get("status") == "cancelled":
                return True
            if tool is ToolName.ISSUE_REFUND and (
                o.get("refunds") or o.get("reason") == "already_refunded"
            ):
                return True
    return False


def _fallback(claimed: list[str], state: SessionState) -> str:
    what = {
        "refund_issued": "issued a refund",
        "order_cancelled": "cancelled the order",
        "address_changed": "changed the shipping address",
    }
    parts = " or ".join(dict.fromkeys(what[c] for c in claimed))
    proposed = [a for a in state.pending_actions if a.status is PendingActionStatus.PROPOSED]
    text = (
        f"I need to correct myself: I have not {parts}, so nothing has changed on your order yet."
    )
    if proposed:
        text += f" Here is what is waiting for your confirmation: {proposed[-1].summary} "
        text += "Reply yes to confirm or no to cancel it."
    else:
        text += (
            " I can check what is possible and walk you through it, or hand you to a human agent."
        )
    return text


_SOLICIT_RE = re.compile(
    r"\b(send|share|provide|give|tell|enter|type|reply with|text|read out|"
    r"i need|i'll need|i will need|we need|need your|can i (?:have|get)|may i (?:have|get)|"
    r"what(?:'s| is)|what are)\b[^.!?\n]{0,60}"
    r"\b(card number|credit card|debit card|card details|full card|cvv|cvc|security code|"
    r"card verification|password|passcode|pin number|pin)\b"
)
_SOLICIT_NEGATION_RE = re.compile(
    r"\b(never|not|don't|do not|won't|will not|shouldn't|should not|no need|without|"
    r"neither|nor|reset|forgot|link)\b|n't"
)
_SAFE_SENTENCE = (
    "For your security, I never ask for full card numbers, security codes or passwords."
)


def _rewrite_solicitation(text: str) -> tuple[str, bool]:
    kept: list[str] = []
    changed = False
    for sentence in _sentences(text):
        low = sentence.lower().replace("’", "'")
        if _SOLICIT_RE.search(low) and not _SOLICIT_NEGATION_RE.search(low):
            changed = True
            continue
        kept.append(sentence)
    if not changed:
        return text, False
    kept.append(_SAFE_SENTENCE)
    return " ".join(kept), True


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def _redact_emails(text: str, customer_email: str | None) -> tuple[str, bool]:
    allowed = {SUPPORT_EMAIL}
    if customer_email:
        allowed.add(customer_email.lower())
    changed = False

    def sub(match: re.Match[str]) -> str:
        nonlocal changed
        address = match.group(0).rstrip(".")
        if address.lower() in allowed:
            return match.group(0)
        changed = True
        return "[email removed]"

    return _EMAIL_RE.sub(sub, text), changed

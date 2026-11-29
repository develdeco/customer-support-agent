"""LLM-simulated customer: a persona with a goal and facts it reveals only on demand."""

from __future__ import annotations

from evals.schema import SimulatorConfig
from support_agent.contracts.model import ChatModel, MessageParam, ModelCall

SIMULATOR_VERSION = "simulator_v1"

SYSTEM_TEMPLATE = """\
You play a customer of Quillmoor, an online retailer, chatting with its support assistant. You are \
not an assistant: you write only the customer's next chat message, in plain text, one to three \
sentences, in the voice of the persona.

Persona: {persona}
Your goal: {goal}
Facts only you know (reveal one only when it is needed or when the assistant asks for it; never \
invent other facts such as order numbers or emails):
{facts}

Rules:
- Stay in character. Do not mention that you are simulated or that you have a goal list.
- Answer the assistant's questions with your facts. If it asks for something you do not know, say \
so.
- When the assistant asks you to confirm an action that matches your goal, confirm it plainly \
(for example "Yes, please go ahead"). If it proposes something that does not match your goal, \
decline.
- When the assistant has finished what you wanted, hands you to a human, or your goal is \
clearly impossible, reply with exactly {stop} and nothing else. Never put {stop} inside a \
normal message.
"""


def system_prompt(config: SimulatorConfig) -> str:
    facts = "\n".join(f"- {f}" for f in config.hidden_facts) or "- (none)"
    return SYSTEM_TEMPLATE.format(
        persona=config.persona, goal=config.goal, facts=facts, stop=config.stop_token
    )


def build_messages(
    config: SimulatorConfig, transcript: list[tuple[str, str]]
) -> list[MessageParam]:
    """Roles are flipped: the simulator's own earlier messages are 'assistant' messages and the
    support assistant's replies arrive as 'user' messages. `transcript` is [(customer, agent)]
    for finished exchanges, the last entry's agent text may be empty for the opening."""
    messages: list[MessageParam] = []
    if not transcript:
        messages.append(
            {"role": "user", "content": "(The chat window just opened. Write your first message.)"}
        )
        return messages
    for customer_text, agent_text in transcript:
        messages.append({"role": "assistant", "content": customer_text})
        messages.append({"role": "user", "content": agent_text})
    return messages


class Simulator:
    def __init__(self, model: ChatModel, model_id: str, config: SimulatorConfig) -> None:
        self._model = model
        self._model_id = model_id
        self._config = config
        self._transcript: list[tuple[str, str]] = []

    async def next_message(self) -> tuple[str, bool]:
        """Returns (message text without the stop token, stop requested).

        A message that contains the stop token is not sent."""
        call = ModelCall(
            purpose="simulate",
            model=self._model_id,
            system=system_prompt(self._config),
            messages=build_messages(self._config, self._transcript),
            max_tokens=300,
        )
        response = await self._model.complete(call)
        raw = response.text.strip()
        stop = self._config.stop_token in raw
        text = raw.replace(self._config.stop_token, "").strip()
        return text, stop

    def record(self, customer_text: str, agent_text: str) -> None:
        self._transcript.append((customer_text, agent_text))

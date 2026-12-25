"""Use the official OpenAI Python types offline. No API client or screenshot."""
from openai.types.responses import ResponseComputerToolCall

from pulso_sdk import ApprovalError, ProposalBroker, SafeSession, Simulator
from pulso_sdk.computer_use import ComputerTurn


def response(*actions: dict) -> bytes:
    # Local fixtures only. In production validate the original bounded JSON
    # before any lossy schema conversion and correlate each response in the host.
    call = ResponseComputerToolCall.model_validate({
        "id": "fixture", "call_id": "fixture_turn", "type": "computer_call",
        "status": "completed", "pending_safety_checks": [], "actions": list(actions),
    }, strict=True)
    return call.model_dump_json(exclude_none=True).encode()


def main():
    sim = Simulator()
    with SafeSession(sim) as sdk:
        broker = ProposalBroker(sdk, sdk.discover()[0], allowed={"click"})
        click = {"type": "click", "x": 400, "y": 240, "button": "left"}
        for decision in (False, True):
            turn = ComputerTurn(broker, frame_size=(1600, 600))
            result = turn.stage(response(click))
            assert result == {"status": "pending", "point": (400, 240)} and not sim.actions
            # Scripted decisions are strictly for this simulator.
            broker.decide(broker.pending, approved=decision)
            assert sim.points == ([(400, 240)] if decision else [])
            try:
                turn.stage(response(click))
            except ApprovalError:
                pass
            else:
                raise AssertionError("replayed turn")
        turn = ComputerTurn(broker, frame_size=(1600, 600))
        try:
            turn.stage(response(click, click))
        except ApprovalError:
            assert broker.pending is None and sim.points == [(400, 240)]
        else:
            raise AssertionError("batch accepted")
        print("OpenAI computer_call | denied, approved once at (400, 240), replay and batch rejected")


if __name__ == "__main__":
    main()

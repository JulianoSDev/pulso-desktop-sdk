"""A human decides in the host process. This example only operates in memory."""
from pulso_sdk import ProposalBroker, SafeSession, Simulator


def main() -> None:
    sim = Simulator()
    with SafeSession(sim, ttl_s=30) as sdk:
        target = sdk.discover()[0]
        broker = ProposalBroker(sdk, target, allowed={"click"})
        # The planner may supply only these two calls, never a target or decision.
        geometry = broker.describe()
        broker.propose(view=geometry["view"], action={"op": "click", "x_norm": 250, "y_norm": 400})

        proposal = broker.pending
        if proposal is None:
            raise RuntimeError("No proposal")
        print("Synthetic desktop. Review the exact operation and target.")
        print(proposal)
        accepted = input("Enter APPROVE to dispatch once in memory. Anything else denies. ") == "APPROVE"
        broker.decide(proposal, approved=accepted)
        assert sim.points == ([(400, 240)] if accepted else [])
        print("Synthetic readback", sim.points)


if __name__ == "__main__":
    main()

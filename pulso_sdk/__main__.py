"""Safe entry point: both commands use only the in-memory simulator."""
import argparse
import json

from . import SafeSession, Simulator
from .benchmark import benchmark


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="show one approved synthetic action and one rejected replay")
    commands.add_parser("mcp", help="serve proposal previews on stdio with a synthetic desktop")
    bench = commands.add_parser("benchmark", help="run the synthetic policy benchmark")
    bench.add_argument("--iterations", type=int, default=200)
    args = parser.parse_args()
    if args.command == "mcp":
        from .mcp import main as mcp_main
        return mcp_main()
    if args.command == "benchmark":
        result = benchmark(args.iterations)
        print(json.dumps(result, indent=2))
        return int(result["passed"] != result["trials"])
    sim = Simulator()
    from .session import ApprovalError
    with SafeSession(sim) as sdk:
        proposal = sdk.prepare(101, {"op": "click", "x_norm": 250, "y_norm": 400})
        # This approval is intentionally scripted only for the synthetic demo.
        approval = sdk.approve(proposal)
        sdk.execute(approval)
        try:
            sdk.execute(approval)
        except ApprovalError:
            print("Synthetic action accepted once; replay rejected. No desktop input sent.")
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

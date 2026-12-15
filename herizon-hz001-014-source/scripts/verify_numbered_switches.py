"""Explicit live switch acceptance. No inference benchmark or tournament."""
import json
import time

from li import cli, power


def main():
    results = []
    try:
        for number in range(1, 13):
            started = time.monotonic()
            code = cli.main(["models", str(number)])
            service = cli._operator_service()
            choice = service.resolve_result(str(number)).choice
            resident = {item["name"] for item in power.loaded()}
            expected = set(choice.tags)
            passed = code == 0 and expected <= resident
            results.append({"number": number, "passed": passed, "exit_code": code,
                            "expected": sorted(expected), "resident": sorted(resident),
                            "seconds": round(time.monotonic() - started, 2)})
            print(json.dumps(results[-1]), flush=True)
    finally:
        restore = cli.main(["models", "6"])
        print(json.dumps({"restored_default_6": restore == 0}), flush=True)
    if not all(row["passed"] for row in results) or restore:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

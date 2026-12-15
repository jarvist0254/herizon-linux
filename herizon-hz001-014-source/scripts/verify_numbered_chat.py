"""Opt-in live functional acceptance, never a benchmark or tournament."""
import json
import time
import sys
import urllib.request
from li import cli, power


def main():
    results = []
    try:
        for number in ([int(value) for value in sys.argv[1:]] or range(1, 13)):
            started = time.monotonic()
            code = cli.main(["models", str(number)])
            choice = cli._operator_service().resolve_result(str(number)).choice
            row = {"number": number, "switch_exit": code}
            try:
                if code:
                    raise RuntimeError("model switch failed")
                body = {"model": choice.route, "chat_only": True,
                        "messages": [{"role": "user", "content": "Write a simple Python function that adds two numbers. Keep the explanation brief."}]}
                request = urllib.request.Request("http://127.0.0.1:8077/v1/chat/completions",
                    data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **power.gateway_authorization_header()})
                with urllib.request.urlopen(request, timeout=320) as response:
                    result = json.load(response)
                answer = result["choices"][0]["message"]["content"]
                row.update(passed=bool(answer.strip()) and "def " in answer,
                           answer=answer, mode=result.get("farm", {}).get("execution_mode"))
            except Exception as error:
                row.update(passed=False, error=str(error))
            row["seconds"] = round(time.monotonic() - started, 2)
            results.append(row)
            print("ACCEPTANCE " + json.dumps(row), flush=True)
    finally:
        restore = cli.main(["models", "6"])
        print(json.dumps({"restored_default_6": restore == 0}), flush=True)
    if not all(row["passed"] for row in results) or restore:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

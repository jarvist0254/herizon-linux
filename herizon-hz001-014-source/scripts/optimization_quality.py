"""Bounded functional checks of the already captured clamp answers.

Only a small loop-free AST subset is executed, with no imports, attributes,
recursion, files, processes, decorators or comprehensions. Unsupported code is
NOT_CHECKED, never silently treated as correct. Original receipts are untouched.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re


def validate_clamp(answer: str) -> dict:
    unknown = {"status": "NOT_CHECKED_UNSUPPORTED_SYNTAX", "functional_pass": None}
    if not isinstance(answer, str) or len(answer) > 20000: return unknown
    fenced = re.fullmatch(r"\s*```(?:python)?\s*\n(.*?)\n```\s*", answer, re.S)
    source = fenced.group(1) if fenced else answer
    try: tree = ast.parse(source)
    except SyntaxError: return {"status": "INVALID_PYTHON", "functional_pass": False}
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "clamp"]
    if len(functions) != 1: return unknown
    function = functions[0]
    if function.decorator_list or function.args.defaults or function.args.kw_defaults or function.args.vararg or function.args.kwarg:
        return unknown
    if len(function.args.args) != 3 or function.args.posonlyargs or function.args.kwonlyargs: return unknown
    allowed = (ast.FunctionDef, ast.arguments, ast.arg, ast.If, ast.Compare, ast.Gt, ast.GtE, ast.Lt,
               ast.LtE, ast.Eq, ast.NotEq, ast.Return, ast.Raise, ast.Call, ast.Name, ast.Load,
               ast.Store, ast.Constant, ast.Expr, ast.IfExp, ast.BoolOp, ast.And, ast.Or,
               ast.Assign, ast.UnaryOp, ast.USub, ast.UAdd)
    safe_calls = {"min", "max", "ValueError"}
    nodes = list(ast.walk(function))
    if len(nodes) > 1000: return unknown
    for node in nodes:
        if not isinstance(node, allowed): return unknown
        if isinstance(node, ast.FunctionDef) and node is not function: return unknown
        if isinstance(node, ast.Name) and node.id.startswith("__"): return unknown
        if isinstance(node, ast.Call) and (not isinstance(node.func, ast.Name) or node.func.id not in safe_calls or node.keywords):
            return unknown
    for node in tree.body:
        if node is function or isinstance(node, ast.Assert): continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str): continue
        return unknown
    namespace = {"__builtins__": {"min": min, "max": max, "ValueError": ValueError, "float": float, "int": int}}
    examples = len(re.findall(r"(?m)^\s*(?:#\s*)?assert\s+", source))
    checks = []
    try:
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<captured-clamp>", "exec"), namespace)
        clamp = namespace["clamp"]
        for values, expected in [((5, 0, 10), 5), ((-5, 0, 10), 0), ((15, 0, 10), 10),
                                 ((0, 0, 10), 0), ((10, 0, 10), 10), ((8, 4, 4), 4),
                                 ((-2.5, -2, 1), -2), ((0.25, -1, 1), 0.25)]:
            checks.append(clamp(*values) == expected)
        try:
            clamp(5, 10, 0)
            checks.append(False)
        except ValueError:
            checks.append(True)
    except Exception as exc:
        return {"status": "CHECKED", "functional_pass": False, "error_type": type(exc).__name__, "assert_examples": examples}
    return {"status": "CHECKED", "functional_pass": all(checks), "cases": len(checks), "assert_examples": examples}


def run(directory: Path, output: Path):
    if output.exists(): raise ValueError("refusing to overwrite quality evidence")
    rows = []
    for path in sorted(directory.glob("*_short.json")):
        raw = path.read_bytes()
        samples = json.loads(raw)
        if not isinstance(samples, list): continue
        for sample in samples:
            if sample.get("status") != "completed": continue
            rows.append({"source": path.name, "source_sha256": hashlib.sha256(raw).hexdigest(),
                "model": sample["model"], "sample": sample["sample"], "context": sample["requested_context"],
                **validate_clamp(sample.get("answer", ""))})
    output.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(json.dumps({"samples": len(rows), "functional_pass": sum(row["functional_pass"] is True for row in rows),
                      "not_checked": sum(row["functional_pass"] is None for row in rows)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.directory, args.output)

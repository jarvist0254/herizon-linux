"""Find VERDICT language emitted unconditionally by a renderer.

§238/§239/§247 were the same defect three times: a renderer computes a number
correctly and then concatenates an interpretation of it that no branch guards, so
the sentence stays put while the data moves. Found by hand each time.
"""
import ast, pathlib, re, sys
ROOT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm')
VERDICT = re.compile(
    r"\b(cancel|survives?|removes?|rested|proves?|explains?|is exactly|does not move|"
    r"holds? \w+ either way|falls from|therefore|so the arm|reason to keep|"
    r"not to change|is the one)\b", re.I)

def docstrings(tree):
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            b = n.body
            if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant) \
                    and isinstance(b[0].value.value, str):
                out.add(id(b[0].value))
    return out

total = 0
for f in sorted(ROOT.glob('scripts/render_*.py')):
    src = f.read_text()
    tree = ast.parse(src)
    docs = docstrings(tree)
    # map: node -> whether any ancestor is a conditional
    guarded = set()
    def walk(node, cond):
        for ch in ast.iter_child_nodes(node):
            c = cond or isinstance(node, (ast.If, ast.IfExp))
            if c:
                guarded.add(id(ch))
            walk(ch, c)
    walk(tree, False)
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            if VERDICT.search(n.value) and id(n) not in guarded:
                hits.append((n.lineno, n.value.strip()[:72]))
    if hits:
        total += len(hits)
        print(f"\n{f.name}: {len(hits)} unguarded verdict string(s)")
        for ln, txt in hits[:6]:
            print(f"   L{ln}: {txt}")
print(f"\nTOTAL unguarded verdict strings: {total}")

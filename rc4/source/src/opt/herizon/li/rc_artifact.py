"""Offline source generation, validation and explicitly approved isolated runs."""
import ast
import symtable
import re
import subprocess
import time

_SOURCES = {
    'word_counter': '''#!/usr/bin/env python3
"""Count words and letters in text provided on standard input."""
import collections
import re
import sys


def analyze(text):
    words = re.findall(r"[a-zA-Z]+(?:'[a-zA-Z]+)?", text.lower())
    return len(words), len(set(words)), collections.Counter(words)


def main():
    text = sys.stdin.read(100001)
    if len(text) > 100000:
        print("Input exceeds 100000 characters.", file=sys.stderr)
        return 2
    count, unique, counts = analyze(text)
    print("Words:", count)
    print("Unique:", unique)
    for word, number in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:10]:
        print(f"{word}: {number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
''',
    'unit_converter': '''#!/usr/bin/env python3
"""Convert temperatures and distances using built-in arithmetic."""
import argparse


def convert(value, unit):
    if unit == "c-to-f":
        return value * 9 / 5 + 32
    if unit == "f-to-c":
        return (value - 32) * 5 / 9
    if unit == "km-to-mi":
        return value * 0.621371192237
    return value / 0.621371192237


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("unit", choices=("c-to-f", "f-to-c", "km-to-mi", "mi-to-km"))
    parser.add_argument("value", type=float)
    args = parser.parse_args()
    print(f"{convert(args.value, args.unit):.4f}")


if __name__ == "__main__":
    main()
''',
    'number_quiz': '''#!/usr/bin/env python3
"""Practice multiplication with five simple offline questions."""
import random


def main():
    rng = random.Random()
    score = 0
    for turn in range(1, 6):
        left, right = rng.randint(1, 10), rng.randint(1, 10)
        try:
            answer = input(f"{turn}/5: {left} x {right} = ")
        except EOFError:
            print("Quiz stopped.")
            return
        try:
            correct = int(answer) == left * right
        except ValueError:
            correct = False
        if correct:
            score += 1
            print("Correct")
        else:
            print(f"Answer: {left * right}")
    print(f"Score: {score}/5")


if __name__ == "__main__":
    main()
''',
}
_SOURCES["task_report"] = '#!/usr/bin/env python3\n"""Offline task-list analyzer: read JSON from stdin and print a useful report.\n\nInput is a JSON list of task objects. Each task has a title and may contain\npriority (1..5), minutes (0..1440), done (boolean), tags (list of strings),\nand due (ISO date). No files, network or third-party packages are used.\n"""\nimport argparse\nimport collections\nimport csv\nimport io\nimport datetime\nimport json\nimport sys\nimport unittest\n\nMAX_INPUT = 200000\nMAX_TASKS = 1000\nMAX_TITLE = 120\nMAX_TAGS = 12\nMAX_TAG = 32\nPRIORITIES = range(1, 6)\n\n\ndef clean_text(value, name, limit):\n    if not isinstance(value, str):\n        raise ValueError(f"{name} must be text")\n    value = value.strip()\n    if not value or len(value) > limit:\n        raise ValueError(f"{name} must contain 1 to {limit} characters")\n    if any(ord(ch) < 32 for ch in value):\n        raise ValueError(f"{name} cannot contain control characters")\n    return value\n\n\ndef parse_date(value):\n    if value is None or value == "":\n        return None\n    if not isinstance(value, str):\n        raise ValueError("due must be an ISO date")\n    try:\n        return datetime.date.fromisoformat(value)\n    except ValueError as exc:\n        raise ValueError("due must be an ISO date") from exc\n\n\ndef parse_tags(value):\n    if value is None:\n        return []\n    if not isinstance(value, list) or len(value) > MAX_TAGS:\n        raise ValueError("tags must be a short list")\n    result = []\n    for tag in value:\n        tag = clean_text(tag, "tag", MAX_TAG).casefold()\n        if tag not in result:\n            result.append(tag)\n    return result\n\n\ndef parse_task(raw):\n    if not isinstance(raw, dict):\n        raise ValueError("each task must be an object")\n    allowed = {"title", "priority", "minutes", "done", "tags", "due"}\n    if set(raw) - allowed:\n        raise ValueError("task contains unknown fields")\n    title = clean_text(raw.get("title"), "title", MAX_TITLE)\n    priority = raw.get("priority", 3)\n    minutes = raw.get("minutes", 0)\n    done = raw.get("done", False)\n    if type(priority) is not int or priority not in PRIORITIES:\n        raise ValueError("priority must be an integer from 1 to 5")\n    if type(minutes) is not int or not 0 <= minutes <= 1440:\n        raise ValueError("minutes must be an integer from 0 to 1440")\n    if type(done) is not bool:\n        raise ValueError("done must be true or false")\n    return {"title": title, "priority": priority, "minutes": minutes,\n            "done": done, "tags": parse_tags(raw.get("tags")),\n            "due": parse_date(raw.get("due"))}\n\n\ndef parse_tasks(text):\n    if len(text) > MAX_INPUT:\n        raise ValueError("input is too large")\n    try:\n        raw = json.loads(text)\n    except json.JSONDecodeError as exc:\n        raise ValueError("input must be valid JSON") from exc\n    if not isinstance(raw, list) or len(raw) > MAX_TASKS:\n        raise ValueError("input must be a list of at most 1000 tasks")\n    result = []\n    for index, item in enumerate(raw, 1):\n        try:\n            result.append(parse_task(item))\n        except ValueError as exc:\n            raise ValueError(f"task {index}: {exc}") from exc\n    return result\n\n\ndef select_tasks(tasks, status="all", tag=None):\n    if status not in ("all", "open", "done"):\n        raise ValueError("invalid status")\n    tag = tag.casefold() if tag else None\n    result = []\n    for task in tasks:\n        if status == "open" and task["done"]:\n            continue\n        if status == "done" and not task["done"]:\n            continue\n        if tag and tag not in task["tags"]:\n            continue\n        result.append(task)\n    return result\n\n\ndef sort_tasks(tasks, order):\n    if order == "priority":\n        key = lambda task: (-task["priority"], task["title"].casefold())\n    elif order == "due":\n        key = lambda task: (task["due"] or datetime.date.max, task["title"].casefold())\n    elif order == "title":\n        key = lambda task: task["title"].casefold()\n    else:\n        raise ValueError("invalid sort order")\n    return sorted(tasks, key=key)\n\n\ndef summarize(tasks, today):\n    completed = sum(task["done"] for task in tasks)\n    open_tasks = [task for task in tasks if not task["done"]]\n    overdue = sum(task["due"] is not None and task["due"] < today for task in open_tasks)\n    tags = collections.Counter(tag for task in tasks for tag in task["tags"])\n    return {"total": len(tasks), "done": completed, "open": len(open_tasks),\n            "overdue": overdue, "minutes": sum(task["minutes"] for task in open_tasks),\n            "tags": tags}\n\n\ndef render_task(task, today):\n    marker = "x" if task["done"] else " "\n    due = task["due"].isoformat() if task["due"] else "none"\n    late = " OVERDUE" if task["due"] and task["due"] < today and not task["done"] else ""\n    tags = ", ".join(task["tags"]) or "none"\n    return (f"[{marker}] {task[\'title\']} | priority {task[\'priority\']} | "\n            f"{task[\'minutes\']} min | due {due}{late} | tags {tags}")\n\n\ndef render_report(tasks, today):\n    summary = summarize(tasks, today)\n    lines = [f"Tasks: {summary[\'total\']} | Open: {summary[\'open\']} | Done: {summary[\'done\']}",\n             f"Overdue: {summary[\'overdue\']} | Open minutes: {summary[\'minutes\']}"]\n    lines.extend(render_task(task, today) for task in tasks)\n    tags = summary["tags"]\n    if tags:\n        lines.append("Tags: " + ", ".join(f"{tag}={count}" for tag, count in sorted(tags.items())))\n    return "\\n".join(lines)\n\n\ndef render_csv(tasks):\n    """Return a portable CSV document without writing files."""\n    output = io.StringIO(newline="")\n    columns = ("title", "priority", "minutes", "done", "tags", "due")\n    writer = csv.DictWriter(output, fieldnames=columns, lineterminator="\\n")\n    writer.writeheader()\n    for task in tasks:\n        # Prefix formula-like text so spreadsheet applications treat it as text.\n        title = task["title"]\n        if title.startswith(("=", "+", "-", "@")):\n            title = "\'" + title\n        tags = "; ".join(task["tags"])\n        if tags.startswith(("=", "+", "-", "@")):\n            tags = "\'" + tags\n        writer.writerow({"title": title, "priority": task["priority"],\n                         "minutes": task["minutes"], "done": task["done"],\n                         "tags": tags,\n                         "due": task["due"].isoformat() if task["due"] else ""})\n    return output.getvalue()\n\n\nclass Tests(unittest.TestCase):\n    def test_empty(self):\n        self.assertEqual(parse_tasks("[]"), [])\n\n    def test_defaults(self):\n        task = parse_task({"title": "Read"})\n        self.assertEqual((task["priority"], task["minutes"], task["done"]), (3, 0, False))\n\n    def test_bad_title(self):\n        with self.assertRaises(ValueError):\n            parse_task({"title": "  "})\n\n    def test_control_character(self):\n        with self.assertRaises(ValueError):\n            parse_task({"title": "bad\\nname"})\n\n    def test_priority_limits(self):\n        for value in (0, 6, True, "3"):\n            with self.subTest(value=value), self.assertRaises(ValueError):\n                parse_task({"title": "A", "priority": value})\n\n    def test_minutes_limits(self):\n        for value in (-1, 1441, False):\n            with self.subTest(value=value), self.assertRaises(ValueError):\n                parse_task({"title": "A", "minutes": value})\n\n    def test_tags_deduplicate(self):\n        self.assertEqual(parse_tags(["Home", "home", "work"]), ["home", "work"])\n\n    def test_dates(self):\n        self.assertEqual(parse_date("2026-03-02"), datetime.date(2026, 3, 2))\n        with self.assertRaises(ValueError):\n            parse_date("2026-99-99")\n\n    def test_unknown_field(self):\n        with self.assertRaises(ValueError):\n            parse_task({"title": "A", "script": "ignored"})\n\n    def test_json_error(self):\n        with self.assertRaises(ValueError):\n            parse_tasks("{")\n\n    def test_filter(self):\n        tasks = [parse_task({"title": "A", "tags": ["work"]}),\n                 parse_task({"title": "B", "done": True})]\n        self.assertEqual([t["title"] for t in select_tasks(tasks, "open", "WORK")], ["A"])\n        self.assertEqual([t["title"] for t in select_tasks(tasks, "done")], ["B"])\n\n    def test_sort(self):\n        tasks = [parse_task({"title": "B", "priority": 1}),\n                 parse_task({"title": "A", "priority": 5})]\n        self.assertEqual([t["title"] for t in sort_tasks(tasks, "priority")], ["A", "B"])\n\n    def test_summary(self):\n        tasks = [parse_task({"title": "A", "due": "2020-01-01", "minutes": 15}),\n                 parse_task({"title": "B", "done": True, "minutes": 30})]\n        result = summarize(tasks, datetime.date(2026, 1, 1))\n        self.assertEqual((result["overdue"], result["minutes"], result["done"]), (1, 15, 1))\n\n    def test_report(self):\n        tasks = [parse_task({"title": "A", "tags": ["work"]})]\n        report = render_report(tasks, datetime.date(2026, 1, 1))\n        self.assertIn("Tasks: 1", report)\n        self.assertIn("work=1", report)\n\n    def test_csv_roundtrip(self):\n        tasks = [parse_task({"title": "Plan, review", "tags": ["work"]})]\n        rows = list(csv.DictReader(io.StringIO(render_csv(tasks))))\n        self.assertEqual(rows[0]["title"], "Plan, review")\n        self.assertEqual(rows[0]["tags"], "work")\n        self.assertEqual(rows[0]["priority"], "3")\n\n    def test_csv_formula_guard(self):\n        tasks = [parse_task({"title": "=1+1", "tags": ["@bad"]})]\n        rows = list(csv.DictReader(io.StringIO(render_csv(tasks))))\n        self.assertEqual(rows[0]["title"], "\'=1+1")\n        self.assertEqual(rows[0]["tags"], "\'@bad")\n\n    def test_csv_empty(self):\n        rows = list(csv.DictReader(io.StringIO(render_csv([]))))\n        self.assertEqual(rows, [])\n\n\ndef main(argv=None):\n    parser = argparse.ArgumentParser(description=__doc__)\n    parser.add_argument("--format", choices=("report", "csv"), default="report")\n    parser.add_argument("--status", choices=("all", "open", "done"), default="all")\n    parser.add_argument("--tag", help="show only tasks with this tag")\n    parser.add_argument("--sort", choices=("priority", "due", "title"), default="priority")\n    parser.add_argument("--today", help="override today\'s date (YYYY-MM-DD)")\n    parser.add_argument("--self-test", action="store_true", help="run built-in tests")\n    args = parser.parse_args(argv)\n    if args.self_test:\n        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Tests)\n        return 0 if unittest.TextTestRunner().run(suite).wasSuccessful() else 1\n    try:\n        today = parse_date(args.today) if args.today else datetime.date.today()\n        data = sys.stdin.read(MAX_INPUT + 1)\n        tasks = parse_tasks(data)\n        tasks = select_tasks(tasks, args.status, args.tag)\n        tasks = sort_tasks(tasks, args.sort)\n        if args.format == "csv":\n            print(render_csv(tasks), end="")\n        else:\n            print(render_report(tasks, today))\n        return 0\n    except ValueError as exc:\n        print(f"Error: {exc}", file=sys.stderr)\n        return 2\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
_CASES = {
 'task_report': (['--today', '2026-01-01'], '[{"title":"Plan","minutes":15}]', ('Tasks: 1', 'Open minutes: 15', 'Plan')),
 'word_counter': ([], 'Red blue red\n', ('Words: 3', 'Unique: 2', 'red: 2')),
 'unit_converter': (['c-to-f', '100'], '', ('212.0000',)),
 'number_quiz': ([], '', ('Quiz stopped.',)),
}
_DESCRIPTIONS = {
 'task_report': 'An offline JSON task-list reporter with filters, sorting and built-in tests.',
 'word_counter': 'An offline text analyzer that counts words from standard input.',
 'unit_converter': 'An offline temperature and distance converter.',
 'number_quiz': 'An offline five-question multiplication quiz.',
}



# Generated source is restricted to small, standalone, text-in/text-out utilities.
# This policy complements namespace isolation. It is not a Python sandbox by itself.
_MODULES = {
    'math': None, 'statistics': {'mean','median','mode','stdev','variance','median_low','median_high'},
    'collections': {'Counter','defaultdict','deque'}, 'sys': {'stdin','stdout','argv'},
    'json': {'dumps', 'loads'}, 're': {'findall','sub','split','match','search','fullmatch'},
    'random': {'choice','randint','random','sample','shuffle','randrange','seed'},
    'csv': {'reader','writer','DictReader','DictWriter'},
}
_CALLS = set(('abs all any bin bool chr dict divmod enumerate filter float format frozenset hex '
              'input int isinstance len list map max min next oct ord pow print range reversed round '
              'set sorted str sum tuple zip iter slice ValueError IndexError TypeError RuntimeError '
              'Exception OverflowError ZeroDivisionError SystemExit').split())
_METHODS = set(('lower upper strip split splitlines splitext join append extend insert sort reverse '
                'count index replace startswith endswith read readlines readline write capitalize '
                'title isalpha isdigit isalnum isspace isdecimal isnumeric islower isupper '
                'get keys fromkeys items values pop remove add update union intersection difference most_common '
                'discard find rfind rsplit lstrip rstrip casefold partition rpartition copy '
                'writerow writerows writeheader setdefault groups group').split())
_FORBIDDEN = set(('eval exec compile open breakpoint help vars dir getattr setattr delattr globals locals '
                  'memoryview super object type importlib builtins exit quit').split())


def _module_attr(module, attr):
    allowed = _MODULES[module]
    return not attr.startswith('_') and (allowed is None or attr in allowed)


def validate(code):
    if not isinstance(code, str) or not code.strip() or len(code) > 100000:
        raise ValueError('Empty or oversized Python source')
    trusted = code in _SOURCES.values()
    if not trusted:
        if len(code.encode()) > 12000 or len(code.splitlines()) > 180:
            raise ValueError('Ask for a smaller, self-contained step')
        if any(not ch.isprintable() and ch not in '\n\t' for ch in code):
            raise ValueError('Hidden control characters in draft')
        if re.search(r'(?im)^[ \t]*#[^\n]*coding[:=]', code):
            raise ValueError('Changing the Python source encoding is not supported')
    try:
        tree = ast.parse(code, filename='<draft>')
        compile(tree, '<draft>', 'exec', dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError('Python syntax failed: ' + str(exc)) from exc
    if trusted:
        return
    nodes = list(ast.walk(tree))
    modules, allowed = {}, _CALLS.copy()
    visible = False
    for node in nodes:
        if isinstance(node, ast.Import):
            for entry in node.names:
                if entry.name not in _MODULES:
                    raise ValueError('Unsupported import. Use offline text or arithmetic only')
                modules[entry.asname or entry.name] = entry.name
        if isinstance(node, ast.ImportFrom):
            if node.level or node.module not in _MODULES:
                raise ValueError('Unsupported module')
            for entry in node.names:
                if entry.name == '*' or not _module_attr(node.module, entry.name):
                    raise ValueError('Unsupported import')
                allowed.add(entry.asname or entry.name)
        if isinstance(node, ast.FunctionDef):
            if node.decorator_list or node.name.startswith('__'):
                raise ValueError('Decorators and special functions are unavailable')
            allowed.add(node.name)
    for node in nodes:
        if isinstance(node, (ast.AsyncFunctionDef, ast.ClassDef, ast.Global, ast.Nonlocal, ast.Pass)):
            raise ValueError('Use plain functions without placeholders')
        if isinstance(node, ast.Name) and (node.id in _FORBIDDEN or
                (node.id.startswith('__') and node.id != '__name__')):
            raise ValueError('Unsupported operation in draft')
        if isinstance(node, ast.Attribute):
            base = node.value.id if isinstance(node.value, ast.Name) else None
            if not (_module_attr(modules[base], node.attr) if base in modules else node.attr in _METHODS):
                raise ValueError('Unsupported attribute in draft')
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id not in allowed:
                    raise ValueError('Unsupported function in draft')
                visible |= node.func.id == 'print'
            elif isinstance(node.func, ast.Attribute):
                visible |= node.func.attr in ('write','writerow','writerows')
            else:
                raise ValueError('Indirect calls are unavailable')
    if not visible:
        raise ValueError('No printable output found. Ask for a complete utility')
    table = symtable.symtable(code,'<draft>','exec')
    known = _CALLS | {'__name__', 'EOFError','KeyError','IndexError','ArithmeticError','AssertionError',
                      'StopIteration','OverflowError','AttributeError','NameError','Exception'}
    known.update(s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported())
    scopes = [table]
    while scopes:
        scope = scopes.pop()
        for symbol in scope.get_symbols():
            if symbol.is_referenced() and symbol.is_global() and symbol.get_name() not in known:
                raise ValueError('Undefined or unsupported name in draft')
        scopes.extend(scope.get_children())


def _exact(request):
    """Only whole, unqualified utility requests may use previously reviewed source."""
    text = ' '.join(request.lower().strip(' .!?').split())
    text = re.sub(r'^(?:(?:please|can you|could you|make|create|give|write|generate|draft|build|me|a|an|simple|basic|python3?|script|program|utility|for|to) )+', '', text)
    text = re.sub(r' (?:in python3?|python3? script|script|program|utility|on (?:my |the )?desktop)$', '', text)
    return {'word counter':'word_counter', 'word count':'word_counter', 'count words':'word_counter',
            'unit converter':'unit_converter', 'multiplication quiz':'number_quiz',
            'task report':'task_report', 'task list report':'task_report'}.get(text)


def _source(raw):
    if not isinstance(raw, str) or len(raw)>16000:
        raise ValueError('Invalid generation response')
    raw = raw.strip()
    if '~~~' in raw or chr(96)*3 in raw:
        marker = r'(?:~{3}|\x60{3})'
        blocks = re.findall(marker+r'(?:python3?|py)?[ \t]*\n(.*?)'+marker, raw, re.S|re.I)
        if len(blocks)!=1:
            raise ValueError('Expected one complete Python source block')
        raw = blocks[0].strip()
    code = raw.rstrip()+'\n'
    validate(code)
    if code in _SOURCES.values():
        raise ValueError('Unexpected built-in utility for a custom request')
    return code


def checked_task(text):
    """Only in a local Python conversion task, a decimal coefficient is not a code.

    Keep identity numbers, explicit sensitive terms and all unrelated checks
    intact. This text is used only to make privacy decisions, never as source.
    """
    if not re.search(r'(?i)\b(?:convert\w*|distance|kilomet\w*|miles|degrees|temperature|metres|meters|pounds|ounces|units)\b',text):
        return text
    return re.sub(r'(?i)\b(using|factor (?:of|is)|multiply by|times) [0-9]{1,3}\.[0-9]{6,10}\b',
                  r'\1 a decimal coefficient',text)

def _calls(tree):
    return {getattr(n.func,'id',None) or getattr(n.func,'attr','')
            for n in ast.walk(tree) if isinstance(n,ast.Call)}

def deliverables(request):
    """Collect explicitly requested numeric outputs in order across additive edits."""
    names=[]
    for part in request.split('\nRevision: '):
        if re.search(r'\b(?:instead|replace|remove|no longer|rather than|drop|only)\b',part,re.I):
            names.clear()
        for clause in re.findall(r'(?i)\b(?:compute|show|print|report|display|output|calculate|return)\b([^\n.!?;]+)',part):
            for item in re.findall(r'(?i)\b(?:minimum|maximum|arithmetic mean|mean|average|median|mode|sum|total|count|range|variance|standard deviation)\b',clause):
                if item.lower() not in names:names.append(item.lower())
    return names

def _ordered_words(request):
    task=request.casefold()
    return bool(re.search(r'\bwords?\b',task) and re.search(r'\b(?:distinct|unique|deduplicate)\b',task)
                and re.search(r'\b(?:sort\w*|alphabetic\w*)\b',task))

def input_layout(request):
    """Infer the stdin shape from the input clause, never from the output layout."""
    result=''
    for line in request.casefold().splitlines():
        edit=re.match(r'^revision:\s*(?:please )?(?:use |(?:separate|split) (?:the )?(?:input|number|value|integer)s? (?:with|by) )(?:a |the )?(comma|tab|space)s?\b',line)
        if edit:
            result=edit[1]
            continue
        m=re.search(r'\b(?:reads?|reading|accepts?|asks? for|takes?|taking|inputs?|enters?|receives?|prompts? for)\b',line)
        if not m:continue
        clause=re.split(r'\b(?:prints?|displays?|reports?|outputs?|returns?|calculates?|computes?|shows?|finds?|converts?)\b|[.!?;]',line[m.start():],maxsplit=1)[0]
        if re.search(r'\b(?:(?:two|three|four|multiple|several|[2-9]) (?:input )?lines|(?:separate|different|successive) lines|one (?:value |number )?per line)\b',clause):
            result='multiline'
        elif re.search(r'\b(?:comma[ -]separated|separated by (?:a |the )?commas?)\b',clause):
            result='comma'
        elif re.search(r'\b(?:tab[ -]separated|separated by (?:a |the )?tabs?)\b',clause):
            result='tab'
        elif (re.search(r'\b(?:(?:white)?space[ -]separated|separated by (?:a |the )?(?:white)?spaces?)\b',clause)
              or re.search(r'\b(?:two|three|four|five|[2-9]|pair of|several|multiple) (?:whole |decimal |positive |negative |signed )?(?:numbers|integers|floats|values|digits|words)\b',clause)):
            result='space'
        elif re.search(r'\b(?:one|same|single) (?:input )?line\b',clause):
            result='line'
    return result

def _input_requirement(tree,layout):
    """Reject obvious contradictions without executing the unreviewed source."""
    if not layout:return
    if layout=='multiline':raise ValueError('The sandbox accepts one line of input')
    def read(n):
        return isinstance(n,ast.Call) and (
            isinstance(n.func,ast.Name) and n.func.id=='input' or
            isinstance(n.func,ast.Attribute) and n.func.attr in ('read','readline','readlines'))
    aliases=set()
    def raw_line(node):
        while (isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)
               and node.func.attr in ('strip','lstrip','rstrip')):
            node=node.func.value
        return read(node) or isinstance(node,ast.Name) and node.id in aliases
    for stmt in ast.walk(tree):
        if isinstance(stmt,ast.Assign) and raw_line(stmt.value):
            aliases.update(t.id for t in stmt.targets if isinstance(t,ast.Name))
    count=sum(read(n) for n in ast.walk(tree))
    explanation='Read one line with input() once, then split it into values'
    if count>1:
        raise ValueError(explanation)
    if layout=='line':return
    for node in ast.walk(tree):
        if not isinstance(node,ast.Call):continue
        if isinstance(node.func,ast.Name) and node.func.id in ('int','float') and node.args:
            if raw_line(node.args[0]):raise ValueError(explanation)
        # Only check an untransformed input line. A CSV reader, regex parser
        # or a line normalized with replace() may legitimately split elsewhere.
        if (not isinstance(node.func,ast.Attribute) or node.func.attr not in ('split','rsplit')
                or not raw_line(node.func.value)):continue
        sep=node.args[0] if node.args else next((k.value for k in node.keywords if k.arg=='sep'),None)
        if sep and not isinstance(sep,ast.Constant):continue
        sep=sep.value if sep else None
        if sep not in {'comma':(',',),'tab':(None,'\t'),'space':(None,' ')}[layout]:
            raise ValueError('Use the requested '+layout+' delimiter when splitting the input')

def _input_instruction(layout):
    parser={'space':'input().split()', 'comma':"input().split(',')", 'tab':r"input().split('\t')"}.get(layout)
    if not parser:return ''
    return ('\nAll values are on one line separated by '+layout+'s. Call input() exactly once. '
            'Use '+parser+' and convert each value separately.')

def _numeric_operands(tree):
    """Catch text in unambiguously numeric operations, without running user code.

    Follow simple local assignments and one call to a named helper. Don't infer
    types across branches, transforms, or text repetition by an integer.
    """
    functions={n.name:n for n in tree.body if isinstance(n,ast.FunctionDef)}
    def check(body, strings, follow):
        def raw(n):
            while (isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                   and n.func.attr in ('strip','rstrip','lstrip')):
                n=n.func.value
            return (isinstance(n,ast.Name) and n.id in strings or
                    isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='input')
        for stmt in body:
            if isinstance(stmt,ast.FunctionDef):continue
            if isinstance(stmt,(ast.If,ast.Try,ast.For,ast.While)):
                strings.clear()
                continue
            for n in ast.walk(stmt):
                if isinstance(n,ast.BinOp):
                    if ((isinstance(n.op,(ast.Div,ast.FloorDiv,ast.Sub,ast.Pow)) and (raw(n.left) or raw(n.right))) or
                        (isinstance(n.op,ast.Mult) and any(raw(a) and isinstance(b,ast.Constant) and
                         isinstance(b.value,float) for a,b in ((n.left,n.right),(n.right,n.left))))):
                        raise ValueError('Convert numeric input with float(input()) or int(input()) before arithmetic')
                if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in functions:
                    f=functions[n.func.id]
                    if follow:
                        check(f.body,{p.arg for p,v in zip(f.args.args,n.args) if raw(v)},False)
            if isinstance(stmt,ast.Assign):
                is_text=raw(stmt.value)
                for t in stmt.targets:
                    if isinstance(t,ast.Name):
                        if is_text:strings.add(t.id)
                        else:strings.discard(t.id)
    check(tree.body,set(),True)
    for func in functions.values():
        check(func.body,set(),True)

def _requirements(tree,request):
    """Detect clear structural omissions. Only reviewed tests establish actual behavior."""
    task=request.casefold()
    calls=_calls(tree)
    refs={n.attr for n in ast.walk(tree) if isinstance(n,ast.Attribute)}
    requested=deliverables(request)
    if len(requested)>1 and re.search(r'(?i)one (?:[a-z]+ )?per line|separate lines',request):
        prints=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='print']
        if len(prints)<len(requested) and not any(isinstance(n,(ast.For,ast.While,ast.comprehension,ast.Starred))
              or isinstance(n,ast.Constant) and isinstance(n.value,str) and '\n' in n.value
              for n in ast.walk(tree)):
            raise ValueError('Print every requested result on its own line: '+', '.join(requested))
    if (re.search(r'\b(?:reads?|reading|from|accepts?|asks? for|prompts? for)\b.{0,60}\b(?:inputs?|stdin|numbers?|integers?|words?|text|line)\b',task)
            and not (calls & {'input','read','readline','readlines'} or any(isinstance(n,ast.Attribute)
                     and n.attr in ('stdin','argv') for n in ast.walk(tree)))):
        raise ValueError('Read the requested input instead of using fixed example values')
    if re.search(r'\b(distinct|unique|dedup\w*)\b|(?:remove|without|ignore|drop) duplicates',task):
        if not (calls & {'set','frozenset','dict','fromkeys','Counter','add','setdefault'}
                or any(isinstance(n,(ast.SetComp,ast.DictComp,ast.NotIn,ast.In,ast.Dict)) for n in ast.walk(tree))):
            raise ValueError('The result must contain distinct values. Remove duplicates before printing')
    if re.search(r'\b(?:ignor\w* case|case.insensitive\w*|regardless of case)\b',task) and not refs & {'lower','casefold','upper'}:
        raise ValueError('Normalize the input case before comparing values')
    if _ordered_words(request) and not calls & {'sorted','sort'} and not any(
            isinstance(n,(ast.Lt,ast.Gt,ast.GtE,ast.LtE)) for n in ast.walk(tree)):
        raise ValueError('Sort the distinct values in the order requested')
    if re.search(r'\b(?:mean|average)\b',task) and not ('mean' in calls or any(isinstance(n,ast.Div) for n in ast.walk(tree))):
        raise ValueError('The requested arithmetic mean calculation is missing')
    if re.search(r'\b(?:minimum|min)\b',task) and re.search(r'\b(?:maximum|max)\b',task):
        if not ({'min','max'}<=calls or calls & {'sorted','sort'} or
                any(isinstance(n,(ast.Lt,ast.LtE,ast.Gt,ast.GtE)) for n in ast.walk(tree))):
            raise ValueError('Preserve both minimum and maximum calculations')

class _RepairError(ValueError):
    """Fixed diagnostic safe to include in a repair retry."""


def _repair_hint(kind):
    return {'ZeroDivisionError':'Handle a zero denominator explicitly without dividing by zero.',
            'ValueError':'Parse the expected input format and handle invalid values explicitly.',
            'EOFError':'Read the input once and parse the single line supplied by the user.',
            'IndexError':'Check bounds before indexing.'}.get(kind,'Correct the operation that failed.')


def repair_request(kind):
    if kind not in ProgramFailure.KINDS:
        raise ValueError('Unknown run failure')
    return ('The isolated run raised '+kind+'. '+_repair_hint(kind)+
            ' For invalid input, display a helpful message once and finish normally. '
            'If the caller prints the result, return a message string. Do not raise an exception. '
            'Preserve the requested behavior for valid input.')


def repair_kind(delta):
    """Only a known, complete repair instruction can take the automatic retry route."""
    return next((k for k in ProgramFailure.KINDS if delta==repair_request(k)),None)


def _check_repair(tree):
    """Reject obvious re-throws and duplicate messages in an automatic repair."""
    def call(n):
        return n.func.id if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) else None
    def printed(n):
        return isinstance(n,ast.Expr) and call(n.value)=='print'
    def lines(node):
        for n in ast.walk(node):
            for field in ('body','orelse','finalbody'):
                block=getattr(n,field,None)
                if isinstance(block,list):yield block
    # Permit explicit exceptions handled in the same script. An uncaught
    # raise is not a normal exit for an invalid input.
    catches=set()
    for t in ast.walk(tree):
        if isinstance(t,ast.Try):
            handlers={getattr(h.type,'id',None) for h in t.handlers}
            for s in t.body:
                for n in ast.walk(s):
                    if isinstance(n,ast.Raise) and (call(n.exc) in handlers or 'Exception' in handlers):
                        catches.add(n)
    if any(isinstance(n,ast.Raise) and n not in catches for n in ast.walk(tree)):
        raise _RepairError('Print a helpful message and finish normally. Do not raise an exception')
    printed_results=set()
    for block in lines(tree):
        for i,s in enumerate(block):
            if not printed(s):continue
            for arg in s.value.args:
                if call(arg):printed_results.add(call(arg))
                if isinstance(arg,ast.Name) and i:
                    prev=block[i-1]
                    if isinstance(prev,ast.Assign) and any(isinstance(t,ast.Name) and t.id==arg.id for t in prev.targets):
                        printed_results.add(call(prev.value))
    for f in tree.body:
        if not isinstance(f,ast.FunctionDef) or f.name not in printed_results:continue
        for block in lines(f):
            for prev,ret in zip(block,block[1:]):
                if (printed(prev) and isinstance(ret,ast.Return) and
                        (ret.value is None or isinstance(ret.value,ast.Constant) and ret.value.value is None)):
                    raise _RepairError('Return the error message as a string. Print the result once, never print None')

def _literal_output(task):
    """Recognize a standalone request to print fixed words, not a transformation."""
    if '\nRevision: ' in task:
        return None
    line = task.strip().splitlines()[-1]
    m = re.search(r'\b(?:prints?|displays?|outputs?|says?)\s+(.+?)\s*$',line,re.I)
    if not m:
        return None
    lead = re.sub(r'(?i)\b(?:please|hey|i|want|need|can|could|would|will|you|me|a|an|the|'
                  r'short|simple|small|basic|tiny|just|new|another|python3?|program|script|code|'
                  r'write|make|create|build|generate|give|draft|to|for|it|that|this|which|should|must|only)\b',
                  '', line[:m.start()])
    if lead.strip(' ,:'):
        return None
    text=m[1]
    header=re.match(r'(?i)(?:(?:the )?(?:literal )?(?:words?|message|string|phrase|text)\s*:?\s+|exactly\s+)',text)
    if header:text=text[header.end():]
    quote={'"':'"',"'":"'","“":"”","‘":"’"}.get(text[:1])
    if quote:
        end=text.find(quote,1)
        if end<2 or end>161 or text[end+1:].strip(' .!?'):
            return None
        return text[1:end]
    text=text.rstrip('.!?').strip()
    if not header and not re.match(r'(?i)(?:hello|hi|hey|welcome|greetings|good (?:morning|afternoon|evening|night))\b',text):
        return None
    if (not re.fullmatch(r"[\w'-]+(?:[ ,]+[\w'-]+){0,7}",text) or
            re.search(r'(?i)\b(?:then|and|or|of|if|with|plus|using|from|every|for|per|until|in|as|to|'
                      r'times?|twice|once|lines?|places?|digits?|numbers?|values?|decimals?|input|entered|user)\b',text)):
        return None
    return text


def _require_literal(tree, expected):
    # Reject unrelated computation or hidden extra behavior before a preview.
    if len(tree.body)==1 and isinstance(tree.body[0],ast.Expr):
        call=tree.body[0].value
        if (isinstance(call,ast.Call) and isinstance(call.func,ast.Name) and call.func.id=='print'
                and not call.keywords and len(call.args)==1 and isinstance(call.args[0],ast.Constant)
                and call.args[0].value==expected):
            return
    raise ValueError('Print the requested text exactly once with one print call and no user input')


def _purpose(code, request):
    """Reject common non-program answers before offering a review.

    These structural checks are not a claim of semantic correctness.
    """
    tree = ast.parse(code)
    literal = _literal_output(request)
    if literal is not None:
        _require_literal(tree,literal)
        return
    # A replacement is allowed to remove previous functionality.
    current=request.rsplit('\nRevision: ',1)
    revised=current[-1]
    scope=(revised if len(current)>1 and re.search(r'(?i)\b(?:instead|replace|remove|no longer|rather than|drop|only)\b',revised) else request)
    if len(current)>1 and scope==revised:
        # Do not treat the named feature being removed as a requirement.
        scope=re.sub(r'(?i)^(?:instead of|rather than|remove|drop|replace) .+?[, ]+(?=(?:with |print |show |display |return |output |and ))','',scope)
        scope=re.split(r'(?i)\s+(?:instead of|rather than|without|and remove|and drop)\s+',scope,1)[0]
    _input_requirement(tree,input_layout(request))
    _numeric_operands(tree)
    _requirements(tree,scope)
    if len(current)>1 and revised.startswith('The isolated run raised ') and 'finish normally' in revised:
        _check_repair(tree)
    statements = [stmt for stmt in tree.body if not isinstance(stmt, (ast.FunctionDef, ast.Import, ast.ImportFrom))]
    if not any(isinstance(n, ast.Call) for stmt in statements for n in ast.walk(stmt)):
        raise ValueError('The functions have no executable entry point')
    outputs = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Name) and n.func.id == 'print']
    if outputs and all(all(isinstance(a, ast.Constant) for a in n.args) for n in outputs):
        literals = [str(a.value) for n in outputs for a in n.args]
        if not literals or any(v.lower() not in request.lower() for v in literals):
            raise ValueError('The proposed program only prints fixed answers')
    if re.search(r'\b(count\w*|number of|summ\w*|average|mean|total\w*|convert\w*|sort\w*)\b', request, re.I):
        if not any(isinstance(n,(ast.BinOp, ast.Compare, ast.Subscript, ast.AugAssign, ast.For,
                                 ast.comprehension, ast.Attribute)) or
                   (isinstance(n,ast.Call) and isinstance(n.func,ast.Name)
                    and n.func.id not in ('print','input','str','int','float','main')) for n in ast.walk(tree)):
            raise ValueError('The draft contains no calculation or transformation')


def _task_prompt(task):
    """Preserve the requested input type, output shape and meaning of a bound."""
    literal=_literal_output(task)
    if literal is not None:
        return ('Python source: '+task+'\nReturn only a single executable Python 3 print statement. '
                'Use this exact string literal including its case: '+repr(literal)+'. No input, functions, or explanation.')
    query=task.casefold()
    hint=''
    bound=re.search(r'\bup to (\d{1,6})\b(?!\s+(?:terms?|numbers?|elements?|values?|items?|lines?|times?|digits?)\b)',query)
    if bound and re.search(r'\b(?:numbers|series|sequence|multiples|primes|squares|cubes|fibonacci)\b',query):
        hint=('The upper bound limits the values, not how many terms to produce. '
              f'Do not include any value above {bound[1]}. ')
    elif re.search(r'\binitials\b|\b(?:initial|first (?:character|letter)) of (?:each|every) word\b',query):
        hint='Print only the first character from each word, keeping their order. '
    elif re.search(r'\blast (?:letter|character) of (?:every|each) word\b',query):
        hint='Select only the last character of each word. '
    if hint:
        return ('Python source: '+task+'\n'+hint+'Write a complete Python 3 script. '
                'Read any requested input with input(). Print exactly the requested result. Return only code.')
    text_input=bool(re.search(r'\b(?:text|sentence|letter|character|words?|string|vowels?)\b',query)
                    and re.search(r'\b(?:reads?|reading|accepts?|takes?|input|stdin|asks? for)\b',query))
    many=('' if input_layout(task) in ('comma','tab') else
          'Read one line with input(). ' if text_input else
          'If reading multiple numbers, use input().split() and process each number. ')
    return ('Python source: '+task+
            '\nImplement this request in Python 3. Start by defining a function that computes the requested result. '
            'Then call it and print the result. '+many+'No explanation. Return only one code block.')


def generate(request, infer, cancelled, *, partial=False, prior=None):
    if not isinstance(request,str) or not request.strip() or len(request)>4000:
        raise ValueError('Use at most 4000 characters for one task')
    if cancelled():
        raise InterruptedError('Generation cancelled')
    key = None if partial or prior else _exact(request)
    if key:
        code = _SOURCES[key]
        validate(code)
    else:
        task = re.sub(r'\b\d[\d,]*k?[ -]*(?:lines?|loc)\b\s*', '', request, flags=re.I) if partial else request
        prompt = _task_prompt(task)
        outputs=deliverables(task)
        if _ordered_words(task) and re.search(r'(?i)ignor\w* case|case.insensitive|regardless of case',task):
            prompt=('Python source: '+task+'\nUse Python builtins lower, set and sorted. '
                    'Process one full input line. Give the complete executable script in one Python code block.')
        contract=''
        if len(outputs)>1:
            layout=' on separate lines' if re.search(r'(?i)per line|separate lines',task) else ''
            contract='\nOutput all of the following'+layout+': '+', '.join(outputs)+'.'
        if prior:
            from li.haven_context import private
            if private(prior) or '<|' in prior or '|>' in prior or chr(96)*3 in prior:
                raise ValueError('Previous source cannot be sent to the local model')
            validate(prior)
            before,_,delta=task.rpartition('\nRevision: ')
            marker=chr(96)*3
            prompt=('Python source: '+before+'\nExisting source for reference only:\n'+marker+'python\n'+
                    prior.rstrip()+'\n'+marker+'\nNew requirement: '+delta+contract+
                    '\nKeep previous behavior unless explicitly replaced. Return the complete revised script as one code block.')
        shape = _input_instruction(input_layout(task))
        reason = ''
        for attempt in range(2):
            if cancelled():
                raise InterruptedError('Generation cancelled')
            if len((prompt+reason+shape).encode())>4096:
                raise ValueError('Source and request exceed the local draft context. Work on a smaller component')
            raw = infer(prompt + reason + shape)
            if cancelled():
                raise InterruptedError('Generation cancelled')
            try:
                code = _source(raw)
                _purpose(code, request)
                if prior and ast.dump(ast.parse(prior))==ast.dump(ast.parse(code)):
                    raise ValueError('The model repeated the previous source without implementing the change')
                break
            except ValueError as exc:
                if attempt:
                    raise
                if prior:
                    # A verbatim source echo can dominate the next decode.
                    # Rebuild from the combined user requirements without a
                    # second copy of the old solution or its syntax errors.
                    brief=before.strip()
                    if '\n' in brief and not re.search(r'(?i)\b(?:reads?|takes?|prints?|converts?|calculates?)\b',brief.split('\n',1)[0]):
                        brief=brief.split('\n',1)[1]
                    prompt=('Python source: '+brief+'\nNew requirement: '+delta+contract+
                            ' Use simple Python builtins. Return a complete Python script in one code block.')
                    failure=repair_kind(delta)
                    if failure:
                        # Retry once with the original task and a bounded correction.
                        # Keep failed source, exceptions and sample values out of it.
                        prompt=('Python source: '+brief+contract+'\n'+_repair_hint(failure)+
                                ' First check for invalid input. Use if and else so that only valid input reaches the calculation. '
                                'No raise, exit or quit. Use input() and print only the result or a short error message. '
                                'Return the complete script.')
                    elif isinstance(exc,_RepairError):
                        reason='\nCorrection: '+str(exc)+'.'
                elif str(exc).startswith('Read the requested input'):
                    prompt=('Python source: '+task+contract+'\nRead the user input with input() at runtime. '
                            'Process that value, not a fixed example. Print the requested result. '
                            'Give one complete Python 3 script. Return only code.')
                else:
                    reason = ('\nCorrect this problem: '+str(exc).splitlines()[0][:130]+
                              '. Keep every required result.'+contract+' Use simple Python, no files or tests. Return only complete source.')
    return dict(filename=(key or 'herizon_utility')+'.py', code=code, utility=key,
                description='Built-in utility. '+_DESCRIPTIONS[key] if key else 'Local model draft. Check the behavior against your requirements.',
                diagnostics=dict(provenance='audited built-in utility' if key else 'local model Python source',
                                 model_status='not used' if key else 'generated',
                                 physical_lines=len(code.splitlines()), syntax='passed',
                                 functional_test='not run', saved=False))


def needs_input(code):
    """Conservatively identify interactive drafts without evaluating the program."""
    for node in ast.walk(ast.parse(code)):
        if isinstance(node,ast.Name) and node.id=='input':
            return True
        if isinstance(node,ast.Attribute) and node.attr=='stdin':
            return True
        if isinstance(node,ast.ImportFrom) and node.module=='sys' and any(
                item.name=='stdin' for item in node.names):
            return True
    return False


def run_cases(product, stdin=None):
    key = product.get('utility')
    if stdin is not None:
        return [([], stdin, ())]
    if not key:
        return [([], '', ())]
    cases = [_CASES[key]]
    if key == 'task_report':
        cases.extend([(['--self-test'], '', ()),
                      (['--format','csv'], '[{"title":"Plan"}]', ('title,priority,minutes,done,tags,due','Plan,3,0,False'))])
    return cases


class ProgramFailure(RuntimeError):
    """A bounded error category for this client's next correction. No sample data."""
    KINDS = frozenset(('ValueError','TypeError','OverflowError','IndexError','KeyError',
                       'NameError','ZeroDivisionError','EOFError','AttributeError'))

    def __init__(self,kind,message):
        super().__init__(message)
        self.kind=kind if kind in self.KINDS else ''


def run_reviewed(code, cases, cancelled):
    """No fallback to host Python. Only called after a one-time explicit local decision."""
    import tempfile
    validate(code)
    results = []
    for args, inp, expected in cases:
        if cancelled():
            raise InterruptedError('Run cancelled')
        argv = ['/usr/bin/prlimit','--as=268435456','--cpu=3','--fsize=65536','--core=0',
                '--','/usr/bin/bwrap','--die-with-parent','--unshare-all','--new-session',
                '--cap-drop','ALL','--ro-bind','/usr','/usr','--symlink','usr/lib','/lib',
                '--symlink','usr/lib64','/lib64','--dev','/dev','--tmpfs','/tmp',
                '--chdir','/tmp','--clearenv','--setenv','HOME','/tmp','--setenv','PATH','/usr/bin',
                '/usr/bin/python3','-I','-B','-S','-c',code,*args]
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            with subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=out,stderr=err,
                                  env={'PATH':'/usr/bin'},start_new_session=True) as proc:
                deadline = time.monotonic()+8
                try:
                    first = True
                    while True:
                        if cancelled():
                            raise InterruptedError('Run cancelled')
                        if time.monotonic()>deadline:
                            raise RuntimeError('Sandbox timed out')
                        try:
                            proc.communicate(inp.encode() if first else None,timeout=.1)
                            break
                        except subprocess.TimeoutExpired:
                            first = False
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                out.seek(0)
                err.seek(0)
                data = out.read(65536)
                error = err.read(1024)
                if (code == _SOURCES['task_report'] and tuple(args) == ('--self-test',)
                        and not proc.returncode and error.rstrip().endswith(b'OK')):
                    data += error
                    error = b''
                if proc.returncode or error or len(data)>=65536:
                    message=f'Isolated run failed (exit {proc.returncode}). '+safe_output(error)
                    if proc.returncode==1 and error.startswith(b'Traceback (most recent call last):'):
                        kind=error.strip().splitlines()[-1].partition(b':')[0].decode('ascii','replace')
                        if kind in ProgramFailure.KINDS:raise ProgramFailure(kind,message)
                    raise RuntimeError(message)
                output = safe_output(data)
                if any(item not in output for item in expected):
                    raise RuntimeError('Isolated output check failed')
                results.append(output[:2000]+(' [truncated]' if len(output)>2000 else ''))
    return '\n'.join(results)


def safe_output(data):
    return ''.join(c if c.isprintable() or c=='\n' else '?' for c in data.decode('utf8','replace'))

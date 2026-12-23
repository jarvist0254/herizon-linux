"""Offline, bounded artifact drafts. Generated scripts are never saved here.

The model chooses among audited local templates; it does not write executable code.
"""
import ast
import json
import os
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


def validate(code):
    if not isinstance(code, str) or len(code) > 100000:
        raise ValueError('Invalid or oversized Python source')
    try:
        ast.parse(code, filename='<draft>')
        compile(code, '<draft>', 'exec', dont_inherit=True)
    except (SyntaxError, ValueError) as exc:
        raise ValueError('Python syntax failed: ' + str(exc)) from exc
    if code not in _SOURCES.values():
        raise ValueError('Draft does not match an audited template; refusing to execute it')
    return None


def _test_once(code, cancelled, case):
    if cancelled():
        raise InterruptedError('Generation cancelled')
    # Mount only the read-only system runtime, a fresh /dev and proc; unshare all
    # namespaces including network. prlimit bounds memory, CPU and output files.
    argv = ['/usr/bin/prlimit', '--as=268435456', '--cpu=3', '--fsize=1048576',
            '--', '/usr/bin/bwrap', '--die-with-parent', '--unshare-all',
            '--new-session', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib',
            '--symlink', 'usr/lib64', '/lib64', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/tmp', '--chdir', '/tmp', '--clearenv', '--setenv', 'HOME', '/tmp',
            '--setenv', 'PATH', '/usr/bin:/bin', '/usr/bin/python3', '-I', '-c', code]
    args, inp, expected = case
    try:
        process = subprocess.Popen(argv + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        raise RuntimeError('Isolated functional testing unavailable: ' + str(exc)) from exc
    started = time.monotonic()
    try:
        first = True
        while True:
            if cancelled():
                raise InterruptedError('Generation cancelled')
            if time.monotonic() - started > 8:
                raise RuntimeError('Isolated functional test timed out')
            try:
                stdout, stderr = process.communicate(inp.encode() if first else None, timeout=.1)
                break
            except subprocess.TimeoutExpired:
                first = False
        if process.returncode or any(item.encode() not in stdout for item in expected):
            raise RuntimeError('Isolated functional test failed: ' + stderr.decode('utf-8', 'replace')[:500])
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    return 'passed in network-isolated bubblewrap fixture'


def _test(key, code, cancelled):
    result = _test_once(code, cancelled, _CASES[key])
    if key == 'task_report':
        _test_once(code, cancelled, (['--self-test'], '', ()))
        _test_once(code, cancelled, (['--format', 'csv'], '[{"title":"Plan"}]', ('title,priority,minutes,done,tags,due', 'Plan,3,0,False')))
    return result


def generate(request, infer, cancelled):
    if not isinstance(request, str) or not request.strip() or len(request) > 4000:
        raise ValueError('Request must be a nonempty string of at most 4000 characters')
    if cancelled():
        raise InterruptedError('Generation cancelled')
    # The proposal is data only. Exact key membership prevents prompt injection
    # or model text from becoming a filename, executable code, or shell command.
    options = ', '.join(_SOURCES)
    prompt = ('Choose exactly one of these Python project identifiers: ' + options +
              '. Return only JSON like {"project":"word_counter"}. Request: ' + request)
    model_used = False
    model_status = 'invalid response'
    try:
        raw = infer(prompt)
        if not isinstance(raw, str) or len(raw) > 4096:
            raise ValueError('Invalid model response')
        choice = json.loads(raw).get('project')
        model_used = choice in _SOURCES
        model_status = 'valid selection' if model_used else 'invalid project selection'
    except Exception as exc:
        model_status = 'unavailable' if not isinstance(exc, (ValueError, TypeError, AttributeError)) else 'invalid response'
        choice = None
    if cancelled():
        raise InterruptedError('Generation cancelled')
    lower = request.casefold()
    model_choice = choice
    if re.search(r'\b(?:[12]\d\d|300|long|large)\b', lower) or any(w in lower for w in ('task list', 'task report', 'planner')):
        choice = 'task_report'
    elif any(w in lower for w in ('quiz', 'multiplication')):
        choice = 'number_quiz'
    elif any(w in lower for w in ('convert', 'temperature', 'distance')):
        choice = 'unit_converter'
    elif any(w in lower for w in ('word count', 'word counter', 'text analy')):
        choice = 'word_counter'
    elif not model_used:
        choice = 'word_counter'
    model_used = model_used and model_choice == choice
    code = _SOURCES[choice]
    validate(code)
    test = _test(choice, code, cancelled)
    return {'filename': choice + '.py', 'code': code, 'description': _DESCRIPTIONS[choice],
            'diagnostics': {'provenance': 'audited deterministic template; model selected project' if model_used else 'audited deterministic template; local selection',
                            'model_status': model_status, 'physical_lines': len(code.splitlines()), 'syntax': 'passed',
                            'functional_test': test, 'saved': False,
                            'limitations': 'No arbitrary project synthesis; requested line count is not guaranteed.'}}

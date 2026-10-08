"""Exercise file tools only. No model call and no repository-code execution."""

import json
from pathlib import Path

from swe_agent.tools import WorkspaceTools
from swe_agent.workspace import make_run, diff_text, snapshot


def main():
    root = Path(__file__).resolve().parents[1]
    run_dir, workspace, original = make_run(root / "examples/buggy_repo", root / "runs")
    tools = WorkspaceTools(workspace, sandbox=None)
    actions = [
        ("list_files", {}),
        ("read_file", {"path": "src/slugify.py", "start_line": 1, "end_line": 20}),
        ("search", {"query": "replace"}),
        ("read_file", {"path": "../task.txt", "start_line": 1, "end_line": 20}),
        ("replace_text", {"path": "src/slugify.py", "old": "text.lower()", "new": "text.strip().lower()"}),
    ]
    for name, args in actions:
        print(name)
        print(json.dumps(tools.execute(name, args), ensure_ascii=False, indent=2))
    print("Workspace:", workspace)
    print("Patch:")
    print(diff_text(original, snapshot(workspace)))
    print("This is a file-tool exercise, not a complete bug fix or an AI run.")


if __name__ == "__main__":
    main()

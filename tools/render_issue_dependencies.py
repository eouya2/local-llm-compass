#!/usr/bin/env python3
"""Render and validate the repository's canonical issue dependency report."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = REPO_ROOT / "docs/issues.json"
DEFAULT_OUTPUT = REPO_ROOT / "docs/ISSUE_DEPENDENCIES.ko.md"
REPOSITORY_URL = "https://github.com/eouya2/local-llm-compass"

ROLE_ORDER = ("frontend", "backend", "hardware", "recommendation", "infrastructure")
ROLE_NAMES = {
    "frontend": "Frontend",
    "backend": "Backend",
    "hardware": "Hardware",
    "recommendation": "Recommendation",
    "infrastructure": "Infrastructure",
}

# The issue numbers are stable project identifiers, while presentation order is
# role_step + ID. Never sort the report by these numbers.
ISSUE_NUMBERS = {
    **{f"FE-{number:02d}": number for number in range(1, 6)},
    **{f"BE-{number:02d}": number + 5 for number in range(1, 7)},
    **{f"HW-{number:02d}": number + 11 for number in range(1, 6)},
    **{f"REC-{number:02d}": number + 16 for number in range(1, 7)},
    **{f"INF-{number:02d}": number + 22 for number in range(1, 7)},
    "FE-06": 29,
    "REC-07": 30,
    "REC-08": 31,
    "INF-07": 32,
    "INF-08": 33,
}


class ValidationError(ValueError):
    """Raised when the canonical issue graph violates a report invariant."""


def load_issues(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"cannot read canonical issues from {path}: {exc}") from exc
    if not isinstance(data, list):
        raise ValidationError("docs/issues.json must contain a JSON array")
    return data


def milestone_rank(value: Any) -> int:
    match = re.match(r"^M([123])(?:\s|$)", str(value))
    if not match:
        raise ValidationError(f"unsupported milestone value: {value!r}")
    return int(match.group(1))


def _dependency_values(issue: Mapping[str, Any], field: str) -> list[str]:
    value = issue.get(field)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValidationError(f"{issue.get('id', '<unknown>')}: {field} must be a string array")
    if len(value) != len(set(value)):
        raise ValidationError(f"{issue.get('id', '<unknown>')}: duplicate entries in {field}")
    return value


def validate_issues(issues: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    by_id: dict[str, Mapping[str, Any]] = {}
    for issue in issues:
        issue_id = issue.get("id")
        if not isinstance(issue_id, str) or not issue_id:
            raise ValidationError("every issue must have a non-empty string id")
        if issue_id in by_id:
            raise ValidationError(f"duplicate issue id: {issue_id}")
        if issue.get("role") not in ROLE_ORDER:
            raise ValidationError(f"{issue_id}: unknown role {issue.get('role')!r}")
        if not isinstance(issue.get("role_step"), int) or issue["role_step"] < 1:
            raise ValidationError(f"{issue_id}: role_step must be a positive integer")
        if not isinstance(issue.get("title"), str) or not issue["title"]:
            raise ValidationError(f"{issue_id}: title must be a non-empty string")
        milestone_rank(issue.get("milestone"))
        _dependency_values(issue, "depends_on")
        _dependency_values(issue, "integration_after")
        by_id[issue_id] = issue

    source_ids = set(by_id)
    mapped_ids = set(ISSUE_NUMBERS)
    if source_ids != mapped_ids:
        missing_numbers = sorted(source_ids - mapped_ids)
        stale_numbers = sorted(mapped_ids - source_ids)
        raise ValidationError(
            "issue-number mapping differs from canonical IDs; "
            f"missing mappings={missing_numbers}, stale mappings={stale_numbers}"
        )

    combined_dependencies: dict[str, list[str]] = {}
    for issue_id, issue in by_id.items():
        combined = _dependency_values(issue, "depends_on") + _dependency_values(
            issue, "integration_after"
        )
        if issue_id in combined:
            raise ValidationError(f"{issue_id}: issue cannot depend on itself")
        for dependency_id in combined:
            dependency = by_id.get(dependency_id)
            if dependency is None:
                raise ValidationError(f"{issue_id}: missing dependency reference {dependency_id}")
            if milestone_rank(dependency["milestone"]) > milestone_rank(issue["milestone"]):
                raise ValidationError(
                    f"{issue_id}: milestone-backward dependency on {dependency_id} "
                    f"({issue['milestone']} -> {dependency['milestone']})"
                )
            if dependency_id == "INF-07" and issue["role"] != "infrastructure":
                raise ValidationError(
                    f"{issue_id}: product issue must not depend on optional INF-07"
                )
        combined_dependencies[issue_id] = combined

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(issue_id: str, path: list[str]) -> None:
        if issue_id in visiting:
            cycle_start = path.index(issue_id)
            cycle = path[cycle_start:] + [issue_id]
            raise ValidationError("combined dependency cycle: " + " -> ".join(cycle))
        if issue_id in visited:
            return
        visiting.add(issue_id)
        path.append(issue_id)
        for dependency_id in combined_dependencies[issue_id]:
            visit(dependency_id, path)
        path.pop()
        visiting.remove(issue_id)
        visited.add(issue_id)

    for issue_id in sorted(by_id):
        visit(issue_id, [])

    return by_id


def issue_url(issue_id: str) -> str:
    return f"{REPOSITORY_URL}/issues/{ISSUE_NUMBERS[issue_id]}"


def issue_link(issue: Mapping[str, Any]) -> str:
    issue_id = str(issue["id"])
    number = ISSUE_NUMBERS[issue_id]
    return f"[#{number} `{issue_id}` — {issue['title']}]({issue_url(issue_id)})"


def dependency_cell(
    dependency_ids: Sequence[str], by_id: Mapping[str, Mapping[str, Any]]
) -> str:
    if not dependency_ids:
        return "없음"
    return "<br>".join(issue_link(by_id[issue_id]) for issue_id in dependency_ids)


def sorted_role_issues(
    issues: Iterable[Mapping[str, Any]], role: str
) -> list[Mapping[str, Any]]:
    return sorted(
        (issue for issue in issues if issue["role"] == role),
        key=lambda issue: (issue["role_step"], issue["id"]),
    )


def render_report(issues: Sequence[Mapping[str, Any]]) -> str:
    by_id = validate_issues(issues)
    lines = [
        "# Issue 의존성 보고서",
        "",
        "> 이 문서는 `docs/issues.json`에서 `tools/render_issue_dependencies.py`로 생성합니다.",
        "> Issue 번호는 실제 GitHub Issue에 연결하며, 표시 순서는 번호가 아니라 역할별 `role_step`, ID 순서입니다.",
        "",
        "## 의존성 의미",
        "",
        "- **착수 의존성 (`depends_on`)**: 해당 Issue를 시작하기 전에 필요한 계약·fixture 또는 구현입니다.",
        "- **종료 전 통합 (`integration_after`)**: 착수는 막지 않지만 Issue를 닫기 전에 연결·검증해야 하는 작업입니다.",
        "- 검증 그래프는 두 배열의 합집합이며, 누락 참조·순환·마일스톤 역행을 허용하지 않습니다.",
        "",
        "## 역할별 최초 착수 작업",
        "",
        "| 역할 | 바로 착수 가능한 Issue | 비고 |",
        "| --- | --- | --- |",
    ]

    for role in ROLE_ORDER:
        startable = [
            issue for issue in sorted_role_issues(issues, role) if not issue["depends_on"]
        ]
        links = "<br>".join(issue_link(issue) for issue in startable) or "없음"
        note = "`depends_on`이 없는 현재 canonical 작업"
        if role == "hardware":
            note = (
                "HW-01은 착수·종료 Issue 의존성이 모두 없음. "
                "본문의 backend/recommendation 리뷰 승인은 완료 기준이며 dependency edge가 아님"
            )
        lines.append(f"| {ROLE_NAMES[role]} | {links} | {note} |")

    lines.extend(
        [
            "",
            "## 전체 Issue 의존성",
            "",
        ]
    )
    for role in ROLE_ORDER:
        lines.extend(
            [
                f"### {ROLE_NAMES[role]}",
                "",
                "| Step | Issue | 착수 의존성 (`depends_on`) | 종료 전 통합 (`integration_after`) |",
                "| ---: | --- | --- | --- |",
            ]
        )
        for issue in sorted_role_issues(issues, role):
            lines.append(
                "| {step} | {issue} | {start} | {close} |".format(
                    step=issue["role_step"],
                    issue=issue_link(issue),
                    start=dependency_cell(issue["depends_on"], by_id),
                    close=dependency_cell(issue["integration_after"], by_id),
                )
            )
        lines.append("")

    lines.extend(
        [
            "## 재생성 및 검증",
            "",
            "```bash",
            "python3 tools/render_issue_dependencies.py",
            "python3 tools/render_issue_dependencies.py --check",
            "python3 -m unittest tests/test_issue_dependencies.py",
            "```",
            "",
            "`--check`는 canonical JSON의 그래프를 다시 검증하고 이 보고서가 최신인지 비교합니다.",
            "",
        ]
    )
    return "\n".join(lines)


def check_report(output_path: Path, expected: str) -> bool:
    try:
        actual = output_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"stale report: cannot read {output_path}: {exc}", file=sys.stderr)
        return False
    if actual == expected:
        return True
    diff = difflib.unified_diff(
        actual.splitlines(),
        expected.splitlines(),
        fromfile=str(output_path),
        tofile="generated from docs/issues.json",
        lineterm="",
    )
    print("stale report; regenerate with tools/render_issue_dependencies.py", file=sys.stderr)
    for line in diff:
        print(line, file=sys.stderr)
    return False


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate the graph and fail if the generated report is stale",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="print the generated report instead of writing it",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        issues = load_issues(args.input)
        report = render_report(issues)
    except ValidationError as exc:
        print(f"issue dependency validation failed: {exc}", file=sys.stderr)
        return 1

    if args.check:
        if args.stdout:
            print("--check and --stdout cannot be used together", file=sys.stderr)
            return 2
        return 0 if check_report(args.output, report) else 1
    if args.stdout:
        sys.stdout.write(report)
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

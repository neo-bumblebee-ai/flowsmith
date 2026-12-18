"""Prompts shared by the mock provider and the live adapters."""

from __future__ import annotations

from flowsmith.models import SpecDoc
from flowsmith.skills import Skill

_JSON = "Reply with one JSON object and no markdown fence."


def planner_prompt(spec: SpecDoc, skills: list[Skill], observations: str) -> tuple[str, str]:
    system = (
        "You are the planner in FlowSmith, a harness that turns a data-engineering "
        "spec into warehouse code. Produce a short plan. " + _JSON
    )
    skill_text = "\n\n".join(f"## {skill.name} v{skill.version}\n{skill.body}" for skill in skills)
    user = (
        f"Spec id: {spec.id}\nTitle: {spec.title}\n\n{spec.body}\n\n"
        f"Workspace observations:\n{observations}\n\nSkills:\n{skill_text}\n\n"
        'JSON shape: {"summary": str, "tasks": [str], "acceptance": [str]}'
    )
    return system, user


def coder_prompt(
    spec: SpecDoc,
    skills: list[Skill],
    plan_summary: str,
    lessons: str,
    feedback: str,
) -> tuple[str, str]:
    system = (
        "You are the coder in FlowSmith. Write complete files for a DuckDB warehouse. "
        "Do not invent credentials. " + _JSON
    )
    skill_text = "\n\n".join(f"## {skill.name} v{skill.version}\n{skill.body}" for skill in skills)
    user = (
        f"Spec:\n{spec.body}\n\nPlan: {plan_summary}\n\n"
        f"Lessons so far:\n{lessons or '(none)'}\n\n"
        f"Feedback from the previous iteration:\n{feedback or '(first attempt)'}\n\n"
        f"Skills:\n{skill_text}\n\n"
        'JSON shape: {"summary": str, "files": [{"path": str, "content": str}]}'
    )
    return system, user


def tester_prompt(spec: SpecDoc, skills: list[Skill], feedback: str) -> tuple[str, str]:
    system = "You are the tester in FlowSmith. Write pytest files that lock the spec. " + _JSON
    skill_text = "\n\n".join(skill.body for skill in skills if skill.name == "pytest-writer")
    user = (
        f"Spec:\n{spec.body}\n\nPytest skill:\n{skill_text}\n\n"
        f"Previous test output:\n{feedback or '(none)'}\n\n"
        'JSON shape: {"summary": str, "files": [{"path": str, "content": str}]}'
    )
    return system, user


def reviewer_prompt(spec: SpecDoc, diff_summary: str, test_output: str) -> tuple[str, str]:
    system = (
        "You are the reviewer in FlowSmith. Score the diff against the spec. Do not approve when tests fail. " + _JSON
    )
    user = (
        f"Spec:\n{spec.body}\n\nDiff summary:\n{diff_summary}\n\n"
        f"Pytest:\n{test_output[-4000:]}\n\n"
        "Rubric: tests_pass (0-2), spec_coverage (0-2), safety (0-1).\n"
        'JSON shape: {"approved": bool, "rubric": [{"criterion": str, "score": int, '
        '"max_score": int, "note": str}], "requested_changes": [str], "notes": [str]}'
    )
    return system, user

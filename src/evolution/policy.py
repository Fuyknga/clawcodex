"""Closed set of reviewed behaviours. Only IDs cross the proposer/worker boundary."""

from __future__ import annotations

from hashlib import sha256

RULES = {
    "defaults": (
        "When handling defaults, contrast a missing field with a present, valid falsy value "
        "(0, false, empty). Check which values the contract actually permits before changing behavior."
    ),
    "retry": (
        "For retries or persistent writes, reproduce interruption and replay the same input twice. "
        "Check both the stored records and resulting state, including independent owners."
    ),
    "siblings": (
        "For a localized bug, check one sibling field or entry point for the same faulty assumption. "
        "Only change behavior justified by the public requirements."
    ),
    "boundary": (
        "For range, pagination or grouping logic, check equality at a boundary, the item on each "
        "side, and a repeated boundary value. Preserve ordering and any stated limits."
    ),
    "verify": (
        "For a bug fix, prefer a minimal failing public regression before editing. After the last "
        "change rerun that check. If a check is unavailable or denied, say what remains unverified."
    ),
    "flow": (
        "Before editing, trace one public example from its input through each transformation to "
        "the final consumer. Look up the relevant callers and data types. Locate the first "
        "incorrect intermediate state. After editing, trace the example again and a working "
        "case, checking compatibility with existing callers. Respect any execution restrictions."
    ),
    "scope": (
        "Before editing, read nearby public tests to identify two behaviors that must stay "
        "unchanged. Compare the affected path with a similar unaffected one, including any "
        "side effects before the reported symptom. Prefer a minimal change at their divergence. "
        "Review each change against both behaviors before finishing."
    ),
    "focus": (
        "Manage a limited tool budget. Search for a distinctive symbol once and read only "
        "the relevant definitions, caller and nearby public tests. After three investigation "
        "rounds, state a concrete hypothesis and identify the smallest responsible code path. "
        "Do not repeat broad searches. Aim for an evidence-backed small edit by the midpoint, "
        "reserving the remaining rounds to review the diff and check the existing contract. "
        "If still uncertain, seek one discriminating observation rather than guessing."
    ),
}


def rules(policy: str) -> tuple[str, ...]:
    if policy == "base":
        return ()
    parts = tuple(policy.split("+"))
    if len(set(parts)) != len(parts) or any(p not in RULES for p in parts):
        raise ValueError("Unknown or duplicate policy. See 'eval policies'.")
    return parts


def block(policy: str) -> str:
    selected = rules(policy)
    if not selected:
        return ""
    return ("# Evaluation checklist\nApply only where relevant, within existing permissions and task scope.\n"
            + "\n".join("- " + RULES[key] for key in selected))


def fingerprint(policy: str) -> str:
    return sha256(block(policy).encode()).hexdigest()


def alternatives(parent: str, tried: set[str]) -> dict[str, str]:
    """Grow a lineage one action at a time. Never retry the same child of a parent."""
    selected = rules(parent)
    options = {}
    for action, hint in RULES.items():
        child = "+".join((*selected, action))
        if action not in selected and child not in tried:
            options[child] = hint
    return options


def build_prompt(cwd: str, provider, policy: str) -> list[dict]:
    """Use the normal base instructions without personal memories, plans or skill listings."""
    from pathlib import Path

    from src.context_system.builder import _build_workspace_section
    from src.context_system.prompt_assembly import build_full_system_prompt_blocks

    root = Path(cwd).resolve()
    blocks = build_full_system_prompt_blocks(cwd=str(root), provider=provider, include_memory=False)
    blocks.append({"type": "text", "text": _build_workspace_section(root, root)})
    checklist = block(policy)
    if checklist:
        blocks.append({"type": "text", "text": checklist})
    return blocks

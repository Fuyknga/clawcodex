"""Restricted pytest or Django issue repair in a fresh ClawCodex evaluation worker.

Only for reviewed archives prepared by swe_artifact. The model has a fixed
table of public files, never a host shell or a general filesystem API. The
provider still runs on the host. Tests belong in a separate verifier.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path
import stat

from .agent import run_agent
from .snapshot import MAX_FILE_BYTES, _check_link
from .swe_artifact import _editable, _inventory, _parts, _public, _source_root

STATIC_TOOLS = ("Read", "Glob", "Grep", "Edit", "Write")
_OUTPUT = 24_000


def _public_files(workspace: Path) -> dict[str, Path]:
    names = sorted(_inventory(workspace))
    if not any(map(_editable, names)) or not all(_public(_parts(n)) for n in names):
        raise ValueError("Expected an extracted public source tree without control files.")
    _source_root(names)
    return {name: workspace / name for name in names}


def run_swe_agent(workspace: Path, prompt: str, settings: dict) -> dict:
    """Opt in explicitly. Snapshot settings alone cannot enable static edits."""
    _public_files(workspace)
    return run_agent(workspace.resolve(strict=True), prompt, settings, _static_swe=True)


class _Source:
    def __init__(self, workspace: Path):
        self.root = workspace.absolute()
        self.files = _public_files(self.root)
        self.source = _source_root(self.files)
        self.read = set()
        self.ready = False

    def instructions(self) -> str:
        if self.source == "django":
            # Do not put thousands of full paths into every model request.
            summary = (
                "Use Glob or Grep to locate existing production .py files under django/. "
                "django/test/ contains framework code. Tests under tests/ and configuration "
                "files are read-only.\n\n"
            )
        else:
            summary = "Editable files:\n" + "\n".join(filter(_editable, self.files)) + "\n\n"
        return (
            "Static repair only. No execution, Bash, internet or test runs. Use relative paths. "
            "Grep takes a literal substring. Read before editing. An independent verifier runs later.\n"
            + summary
        )

    def _key(self, value: str) -> str:
        # Lexical lookup only. Never stat, expand, or resolve an untrusted path.
        value = value.replace("\\", "/").removesuffix("/")
        if value == self.root.as_posix() or value == ".":
            return ""
        return value.removeprefix(self.root.as_posix() + "/").removeprefix("./")

    def _file(self, key: str) -> Path:
        if key not in self.files:
            raise ValueError("Choose an existing public file using its exact workspace-relative path.")
        path = self.files[key]
        for item in reversed(path.relative_to(self.root).parents):
            p = self.root / item
            _check_link(p.lstat(), key)
        info = path.lstat()
        _check_link(info, key)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES:
            raise ValueError("Unsafe file.")
        return path

    def _target(self, tool: str, args: dict) -> str:
        if tool in ("Glob", "Grep"):
            key = self._key(args.get("path", "."))
            if key and key not in self.files and not any(n.startswith(key + "/") for n in self.files):
                raise ValueError("Search only within the public workspace.")
            return key
        key = self._key(args["file_path"])
        if key not in self.files:
            raise ValueError("Choose an existing public file using its exact workspace-relative path.")
        if tool != "Read" and (not _editable(key) or key not in self.read):
            raise ValueError(f"Read an existing non-test Python source file under {self.source}/ before editing.")
        return key

    def _permission(self, tool, args, context):
        from src.permissions.types import PermissionAllowDecision, PermissionDenyDecision

        try:
            key = self._target(tool, args)
            if tool not in ("Glob", "Grep"):
                self._file(key)
        except (KeyError, OSError, TypeError, ValueError) as error:
            return PermissionDenyDecision(message=str(error))
        return PermissionAllowDecision()

    def _search(self, tool: str, args: dict) -> str:
        folder = self._target(tool, args)
        pattern = args["pattern"]
        if not pattern or len(pattern) > 512:
            raise ValueError("Use a pattern of 1-512 characters.")
        rows = []
        for key in self.files:
            if folder and not (key == folder or key.startswith(folder + "/")):
                continue
            if tool == "Glob":
                if fnmatchcase(key, pattern) or fnmatchcase(key, pattern.removeprefix("**/")):
                    rows.append(key)
            else:
                text = self._file(key).read_text(encoding="utf-8", errors="replace")
                for i, line in enumerate(text.split("\n"), start=1):
                    if pattern in line:
                        rows.append(f"{key}:{i}: {line[:350]}")
                        if len(rows) >= 100:
                            break
            if len(rows) >= 100:
                rows.append("Limit reached. Narrow the pattern or path.")
                break
        return "\n".join(rows) or "No matches."

    def _apply(self, tool: str, args: dict) -> str:
        from src.utils.tool_trace import mark_file_written

        if tool in ("Glob", "Grep"):
            return self._search(tool, args)
        key = self._target(tool, args)
        path = self._file(key)
        if tool == "Read":
            start = max(0, int(args.get("offset", 1)) - 1)
            limit = max(1, min(1000, int(args.get("limit", 500))))
            lines = path.read_text(encoding="utf-8").split("\n")
            self.read.add(key)
            return "\n".join(f"{i+1}\t{lines[i]}" for i in range(start, min(len(lines), start + limit)))
        if tool == "Edit":
            current = path.read_bytes().decode("utf-8")
            old, new = args["old_string"], args["new_string"]
            if not old or old not in current or (not args.get("replace_all") and current.count(old) != 1):
                raise ValueError("old_string must match exactly. Provide enough context for a unique match.")
            if len(new) * current.count(old) > MAX_FILE_BYTES:
                raise ValueError("Replacement too large.")
            text = current.replace(old, new)
        elif tool == "Write":
            text = args["content"]
        else:
            raise ValueError("Unknown tool.")
        data = text.encode("utf-8")
        if b"\0" in data or not data.strip() or len(data) > MAX_FILE_BYTES:
            raise ValueError("Expected nonempty UTF-8 source within the size limit.")
        path.write_bytes(data)
        mark_file_written()
        return f"Updated {key}."

    def call(self, tool, args, context):
        from src.tool_system.protocol import ToolResult

        try:
            result = self._apply(tool, args)
            if len(result) > _OUTPUT:
                result = result[:_OUTPUT] + "\nTruncated. Use offset/limit or narrow the search."
            return ToolResult(tool, result or "No lines.", content_type="text")
        except (KeyError, OSError, TypeError, ValueError) as error:
            return ToolResult(tool, str(error), is_error=True, content_type="text")

    def registry(self, *, provider=None):
        from src.tool_system.build_tool import build_tool
        from src.tool_system.registry import ToolRegistry

        def make(name, summary, required, **optional):
            fields = {k: "string" for k in required}
            fields.update(optional)
            return build_tool(
                name=name, prompt=summary, description=summary, call=partial(self.call, name),
                input_schema={"type": "object", "required": list(required), "additionalProperties": False,
                              "properties": {k: {"type": v} for k, v in fields.items()}},
                check_permissions=partial(self._permission, name),
                is_read_only=lambda _: name in ("Read", "Glob", "Grep"),
                max_result_size_chars=float("inf"),  # bounded above, never persist to the host
            )

        registry = ToolRegistry([
            make("Read", "Read numbered lines, offset starts at 1. Use relative paths.", ("file_path",),
                 offset="integer", limit="integer"),
            make("Glob", "Find public file paths by glob pattern.", ("pattern",), path="string"),
            make("Grep", "Find lines by literal substring (no regex). Optional relative path.",
                 ("pattern",), path="string"),
            make("Edit", f"Replace an exact string in a previously read production {self.source}/*.py file.",
                 ("file_path", "old_string", "new_string"), replace_all="boolean"),
            make("Write", f"Replace a previously read production {self.source}/*.py file. No new files.",
                 ("file_path", "content")),
        ])
        self.ready = True
        return registry


def _install_static_tools(workspace: Path) -> _Source:
    # Only in the disposable one-request interpreter. The server imports both
    # factories inside _build_runtime. Never mutate the interactive registry.
    from src.hooks import config_manager
    from src.tool_system import defaults

    source = _Source(workspace)
    defaults.build_default_registry = source.registry
    config_manager.bootstrap_hook_config_manager = lambda **kwargs: None
    return source

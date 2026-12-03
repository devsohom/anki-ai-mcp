"""Static checks for tool discovery and duplicate MCP registrations."""
from __future__ import annotations

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOLS_ROOT = ROOT / "primitives" / "essential" / "tools"
EXPECTED_NEW_TOOLS = {
    "card_history",
    "card_similarity_search",
    "specification_coverage",
    "card_quality_check",
    "deck_health_check",
    "revision_analytics",
    "review_forecast",
    "revision_planner",
    "exam_readiness_predictor",
    "exam_mode_generate",
    "auto_tag_cards",
    "bulk_card_reformat",
    "smart_filtered_deck",
    "weak_card_detection",
    "duplicate_note_detection",
    "exam_mode_answer_key",
    "get_media_file",
    "replace_note_media",
    "media_audit",
    "transform_media_image",
    "snapshot_note_versions",
    "get_note_version_history",
    "restore_note_version",
    "create_notes_backup",
    "list_notes_backups",
    "restore_notes_backup",
}


def collect_tool_names() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in TOOLS_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                if call is None or not isinstance(call.func, ast.Name) or call.func.id != "Tool":
                    continue
                if not call.args or not isinstance(call.args[0], ast.Constant):
                    continue
                name = call.args[0].value
                if isinstance(name, str):
                    if name in found:
                        raise AssertionError(
                            f"Duplicate MCP tool name '{name}' in {found[name]} and {path}"
                        )
                    found[name] = str(path.relative_to(ROOT))
    return found


class ToolRegistrationTests(unittest.TestCase):
    def test_all_new_modules_exist(self) -> None:
        self.assertTrue((TOOLS_ROOT / "intelligence_tools.py").is_file())
        self.assertTrue((TOOLS_ROOT / "media_manager_tools.py").is_file())
        self.assertTrue((TOOLS_ROOT / "maintenance_tools.py").is_file())

    def test_new_tools_are_registered_once(self) -> None:
        registered = collect_tool_names()
        missing = EXPECTED_NEW_TOOLS - set(registered)
        self.assertEqual(missing, set(), f"Missing tool registrations: {sorted(missing)}")

    def test_existing_and_new_tool_names_are_unique(self) -> None:
        names = collect_tool_names()
        self.assertGreaterEqual(len(names), 80)

    def test_new_tool_modules_use_runtime_resolvable_annotations(self) -> None:
        # The FastMCP wrapper is created in tool_decorator.py. These modules must
        # expose evaluated annotations so Pydantic can resolve typing.Literal,
        # Annotated and other imported names while generating tool argument models.
        for filename in (
            "intelligence_tools.py",
            "media_manager_tools.py",
            "maintenance_tools.py",
        ):
            path = TOOLS_ROOT / filename
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            postponed = any(
                isinstance(node, ast.ImportFrom)
                and node.module == "__future__"
                and any(alias.name == "annotations" for alias in node.names)
                for node in tree.body
            )
            self.assertFalse(
                postponed,
                f"{filename} must not postpone annotations: FastMCP/Pydantic "
                "builds its argument model from the registered wrapper namespace.",
            )


if __name__ == "__main__":
    unittest.main()

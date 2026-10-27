from pathlib import Path

from core.action_loader import discover_actions


EXPECTED_TOOLS = {
    "browser_control",
    "code_helper",
    "computer_control",
    "computer_settings",
    "desktop_control",
    "dev_agent",
    "file_controller",
    "file_processor",
    "flight_finder",
    "game_updater",
    "manage_routine",
    "open_app",
    "reminder",
    "send_message",
    "video_player",
    "weather_report",
    "web_search",
    "window_manager",
    "youtube_video",
}


def test_discover_actions_discovers_all_tools():
    actions_dir = Path(__file__).resolve().parent.parent / "actions"
    registry = discover_actions(actions_dir)

    discovered_names = registry.names()
    assert len(discovered_names) == 19, f"Expected 19 tools, got {len(discovered_names)}: {discovered_names}"
    assert discovered_names == EXPECTED_TOOLS

    decls = registry.get_tool_declarations()
    assert len(decls) == 19
    for decl in decls:
        assert "name" in decl
        assert "description" in decl
        assert "parameters" in decl
        assert decl["parameters"].get("type") == "OBJECT"


def test_discover_actions_collision_handling(tmp_path):
    dummy_dir = tmp_path / "actions"
    dummy_dir.mkdir()

    # Tool that collides with reserved name
    tool_file = dummy_dir / "reserved_tool.py"
    tool_file.write_text(
        'TOOL = {"name": "reserved_core", "description": "desc", "handler": lambda: "ok"}',
        encoding="utf-8",
    )

    logs = []
    registry = discover_actions(dummy_dir, reserved_names={"reserved_core"}, logger=logs.append)
    assert len(registry.names()) == 0
    assert any("collides with a reserved core tool" in log for log in logs)

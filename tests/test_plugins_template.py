import plugins._template as template_plugin
from core.plugin_loader import _validate


def test_template_plugin_validation():
    rec = _validate(template_plugin, "_template.py")
    assert rec.valid is True, f"Template validation failed: {rec.error}"
    assert rec.name == "my_plugin"
    assert rec.error == ""
    assert isinstance(rec.description, str) and len(rec.description) > 0
    assert rec.parameters.get("type") == "OBJECT"
    assert callable(rec.run)


def test_template_plugin_run():
    class DummyPlayer:
        def __init__(self):
            self.logs = []

        def write_log(self, msg):
            self.logs.append(msg)

    player = DummyPlayer()
    res = template_plugin.run({"example_arg": "world"}, player=player)
    assert res == "Did the thing with world."
    assert "JARVIS: Did the thing with world." in player.logs

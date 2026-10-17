def test_app_import_offscreen(monkeypatch):
    """Verify that importing main succeeds under offscreen Qt platform without initializing audio."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    import main
    assert hasattr(main, "JarvisLive")
    assert hasattr(main, "JarvisUI")
    assert hasattr(main, "main")
    assert callable(main.main)

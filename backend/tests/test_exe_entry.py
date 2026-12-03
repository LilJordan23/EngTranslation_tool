from exe_entry import _browser_disabled, _reuse_existing_instance


def test_browser_can_be_disabled_for_native_macos_shell(monkeypatch):
    monkeypatch.setenv("SCITRANS_NO_BROWSER", "1")

    assert _browser_disabled()


def test_browser_is_enabled_by_default(monkeypatch):
    monkeypatch.delenv("SCITRANS_NO_BROWSER", raising=False)

    assert not _browser_disabled()


def test_native_launcher_can_disable_instance_reuse(monkeypatch):
    monkeypatch.setenv("SCITRANS_REUSE_EXISTING", "0")

    assert not _reuse_existing_instance()


def test_instance_reuse_is_enabled_by_default(monkeypatch):
    monkeypatch.delenv("SCITRANS_REUSE_EXISTING", raising=False)

    assert _reuse_existing_instance()

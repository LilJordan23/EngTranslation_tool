from app.config import _frozen_project_dir


def test_macos_app_uses_application_support_for_mutable_data(tmp_path):
    executable = tmp_path / "Applications" / "SciTrans.app" / "Contents" / "MacOS" / "SciTrans"
    home = tmp_path / "home"

    project_dir = _frozen_project_dir(
        executable,
        platform="darwin",
        home=home,
    )

    assert project_dir == home / "Library" / "Application Support" / "SciTrans"


def test_standalone_frozen_executable_keeps_sibling_workspace(tmp_path):
    executable = tmp_path / "Applications" / "SciTrans"

    project_dir = _frozen_project_dir(
        executable,
        platform="darwin",
        home=tmp_path / "home",
    )

    assert project_dir == executable.resolve().parent

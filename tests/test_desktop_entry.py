import pytest

from stealthmaven_desktop import __main__, __version__


def test_version_flag_prints_the_package_version(capsys):
    with pytest.raises(SystemExit) as stop:
        __main__.main(["--version"])
    assert stop.value.code == 0
    assert __version__ in capsys.readouterr().out

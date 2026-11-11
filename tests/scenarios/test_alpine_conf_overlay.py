import pytest

from alpine_tests.boot_media import BootMediaProvider
from alpine_tests.machine import Machine
from alpine_tests.matrix import integration_setup_bootable_scenarios
from alpine_tests.models import SetupAlpineConfig, SetupBootableConfig, SmokeLoginConfig
from alpine_tests.provisioners.interactive import load_alpine_conf
from alpine_tests.qemu import build_qemu_launch_plan


def test_overlay_is_attached_only_to_installer_phases(tmp_path):
    scenario = integration_setup_bootable_scenarios()[0]
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    overlay = tmp_path / 'alpine-conf.iso'
    overlay.touch()
    provider = BootMediaProvider(tmp_path / 'alpine.iso', alpine_conf_iso=overlay)
    assert [type(phase.config) for phase in scenario.phases] == [
        SetupBootableConfig, SetupAlpineConfig, SmokeLoginConfig,
    ]
    for phase in scenario.phases:
        media = provider.resolve(machine, scenario, phase)
        plan = build_qemu_launch_plan(scenario, phase, media)
        attached = not isinstance(phase.config, SmokeLoginConfig)
        assert (media.alpine_conf_iso is not None) == attached
        assert (f'media=cdrom,readonly=on,file={overlay}' in plan.args) == attached
        assert media.metadata()['alpine_conf_iso'] == ({'path': str(overlay)} if attached else None)


@pytest.mark.parametrize('failure', [False, True])
def test_overlay_copy_must_succeed_before_loaded_event(tmp_path, monkeypatch, failure):
    scenario = integration_setup_bootable_scenarios()[0]
    machine = Machine(scenario, tmp_path)
    machine.prepare()
    machine.set_boot_media(BootMediaProvider(tmp_path / 'alpine.iso', tmp_path / 'dev.iso').resolve(machine, scenario, scenario.phases[0]))
    commands = []

    def run(console, command, markers, prompts, timeout):
        commands.append(command)
        if failure:
            raise RuntimeError('copy failed')

    monkeypatch.setattr('alpine_tests.provisioners.interactive.run_shell_command', run)
    if failure:
        with pytest.raises(RuntimeError, match='copy failed'):
            load_alpine_conf(machine, scenario, scenario.phases[0].config.login, None)
    else:
        load_alpine_conf(machine, scenario, scenario.phases[0].config.login, None)
    assert 'mount -o ro LABEL=ALPINECONF' in commands[0]
    assert 'cp -a "$source"/. "/${source##*/}/"' in commands[0]
    assert ('console:alpine-conf-loaded' in machine.event_log) == (not failure)


def test_missing_overlay_is_a_cli_usage_error(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, '-m', 'pytest', '--collect-only', '--alpine-conf-iso',
         str(tmp_path / 'missing.iso'), 'tests/'],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 4
    assert 'alpine-conf ISO does not exist' in result.stderr


def test_overlay_copy_preserves_destination_directory_symlinks(tmp_path, monkeypatch):
    import subprocess

    media = tmp_path / 'media'
    guest = tmp_path / 'guest'
    (media / 'sbin').mkdir(parents=True)
    (media / 'sbin/setup-alpine').write_text('development script')
    (guest / 'usr/sbin').mkdir(parents=True)
    (guest / 'sbin').symlink_to('usr/sbin')
    (guest / 'usr/sbin/setup-alpine').write_text('original script')
    scenario = integration_setup_bootable_scenarios()[0]
    machine = Machine(scenario, tmp_path / 'artifacts')
    machine.prepare()
    machine.set_boot_media(BootMediaProvider(tmp_path / 'alpine.iso', tmp_path / 'dev.iso').resolve(machine, scenario, scenario.phases[0]))

    def run(console, command, markers, prompts, timeout):
        command = command.replace('/media/ALPINECONF', str(media))
        command = command.replace('"/${source##*/}', f'"{guest}/${{source##*/}}')
        command = command.replace('"$source" / ', f'"$source" "{guest}/" ')
        command = command.replace('command -v "${tool##*/}"', f'printf "%s" "{guest}/sbin/${{tool##*/}}"')
        subprocess.run(['sh', '-c', 'mount() { :; }; umount() { :; }; ' + command], check=True)

    monkeypatch.setattr('alpine_tests.provisioners.interactive.run_shell_command', run)
    load_alpine_conf(machine, scenario, scenario.phases[0].config.login, None)
    assert (guest / 'sbin').is_symlink()
    assert (guest / 'usr/sbin/setup-alpine').read_text() == 'development script'


def test_overlay_replaces_tools_at_their_installed_paths(tmp_path, monkeypatch):
    import subprocess

    media = tmp_path / "media"
    guest = tmp_path / "guest"
    (media / "sbin").mkdir(parents=True)
    (media / "sbin/setup-alpine").write_text("development script")
    (guest / "usr/sbin").mkdir(parents=True)
    installed = guest / "usr/sbin/setup-alpine"
    installed.write_text("original script")
    scenario = integration_setup_bootable_scenarios()[0]
    machine = Machine(scenario, tmp_path / "artifacts")
    machine.prepare()
    machine.set_boot_media(BootMediaProvider(tmp_path / "alpine.iso", tmp_path / "dev.iso").resolve(machine, scenario, scenario.phases[0]))

    def run(console, command, markers, prompts, timeout):
        command = command.replace("/media/ALPINECONF", str(media))
        command = command.replace('command -v "${tool##*/}"', f'printf "%s" "{installed}"')
        subprocess.run(["sh", "-c", "mount() { :; }; umount() { :; }; " + command], check=True)

    monkeypatch.setattr("alpine_tests.provisioners.interactive.run_shell_command", run)
    load_alpine_conf(machine, scenario, scenario.phases[0].config.login, None)
    assert installed.read_text() == "development script"

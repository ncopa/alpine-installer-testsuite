# Alpine installer test architecture

A scenario describes what to boot and what to check. Pytest selects the
scenarios. The runner starts a new QEMU process for each boot. Phases in
one scenario share disk images, so a later boot can test what an earlier
boot wrote. For requirements, commands, and log files, see the
[README](README.md).

## Scenarios and phases

Each `BootPhase` pairs a boot source with a provisioner configuration.
The provisioner interacts with the guest and checks the result. For
example, a sys-install scenario has two phases.

1. Boot the ISO. Run `setup-alpine` to install the system on disk. Shut
   down the guest so the installer finishes writing to disk.
2. Boot the installed disk. Log in as the new user, check the installed
   system, and verify that the user can shut it down with `doas`.

A diskless persistence test boots the ISO again with the saved configuration
disk attached. The same runner supports both sequences.

`StorageLayout` describes the disks that QEMU presents to the guest.
`SetupAlpineConfig` holds the installer answers, including the root
filesystem and encryption settings. See the [scenario models](alpine_tests/models.py).

## Execution

1. During collection, pytest reads the release flavor and architecture from
   the resolved image filename. It selects scenarios for the requested run
   mode and marks unsupported combinations. See the
   [collection hooks](tests/conftest.py) and [scenario matrix](alpine_tests/matrix.py).
2. The [runner](alpine_tests/runner.py) creates a fresh scenario directory.
   For each phase, the [media provider](alpine_tests/boot_media.py) prepares
   the boot media and attaches the scenario disks. The
   [QEMU backend](alpine_tests/qemu.py) starts the guest and supplies its console.
3. The phase configuration type selects the [provisioner](alpine_tests/provisioners/__init__.py).
   The runner waits for shutdown if the provisioner requests it. It closes
   the backend even if a check fails. A failed phase stops the scenario.
   [Machine](alpine_tests/machine.py) records the result and keeps each
   phase's console output and launch command in its own directory.

Direct callers supply the release and backend. The integration fixture uses
`SubprocessQemuBackend`. Harness tests can use `FakeQemuBackend` to exercise
the runner with a console transcript.

## Adding coverage

- For a new installer combination, extend the corresponding generator in
  the scenario matrix. Give the variant a unique name and select its run modes.
- For a guest state check, use `ShellCheck`. The shared
  [shell helper](alpine_tests/provisioners/interactive.py) checks the exit
  status and matches only the command's output. This prevents terminal echo
  from satisfying the check.
- For a new installer prompt, update the provisioner that drives that
  installer. For a new provisioner, add a configuration type, register it
  in `PROVISIONERS`, and test its behavior.
- For an image restriction, set `required_flavor` or update
  [`unsupported_reason`](alpine_tests/release.py). For an additional media
  tool, update `required_media_tools` in the media provider.

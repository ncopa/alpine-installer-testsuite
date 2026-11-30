import shutil

import pytest

from alpine_tests.matrix import integration_scenarios
from alpine_tests.release import KnownFailureError, known_failure
from alpine_tests.runner import ScenarioFailure, required_host_tools


scenario_generator = integration_scenarios


@pytest.mark.integration
def test_scenario(integration_runner, scenario):
    """Run one scenario against the image given with --iso.

    The scenario's provisioners and shell checks verify the guest; a failure
    reports the boot phase, the reason, and the end of the console output.
    """
    for tool in required_host_tools(scenario):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} not available")

    failure = None
    try:
        integration_runner.run(scenario)
    except ScenarioFailure as exc:
        failure = str(exc)
    if failure is not None:
        expected = known_failure(scenario)
        if expected and expected.failure_marker in failure:
            raise KnownFailureError(f"{expected.reason}\n{failure}")
        pytest.fail(failure, pytrace=False)

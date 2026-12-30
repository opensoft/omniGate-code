"""The same tests and the same code, with the settings of three different kinds of factory."""

import pytest

from testkit.settings import FACTORIES
from testkit.world import World

from . import test_choice, test_closing, test_contact, test_launch, test_lost_records, test_recovery, test_release
from . import test_results, test_returns, test_settle, test_stops

scenario = pytest.mark.scenario
# Tests that name no ring, machine, worker or program themselves.
SAME = [
    test_choice.test_a_machine_asks_again_until_the_factory_has_signed_out,
    test_choice.test_a_late_sign_out_is_signed_in_once,
    test_choice.test_a_choice_for_a_stopped_attempt,
    test_closing.test_a_machine_proves_that_the_input_never_arrived,
    test_closing.test_a_machine_refuses_its_input,
    test_closing.test_a_proven_end_frees_the_place_and_nothing_else,
    test_closing.test_a_proof_after_the_decision,
    test_closing.test_a_stopped_job_closes_with_the_proven_end,
    test_contact.test_work_on_a_closed_attempt_is_told_to_stop,
    test_launch.test_a_second_delivery_starts_nothing,
    test_lost_records.test_a_restart_between_the_choice_and_the_input,
    test_recovery.test_a_restore_from_before_a_redemption,
    test_recovery.test_a_permit_from_before_a_recovery_expires,
    test_recovery.test_a_result_after_a_lost_decision,
    test_release.test_a_withdrawn_approval_stops_the_redemption,
    test_release.test_a_lost_answer_is_repeated,
    test_release.test_a_repeat_after_the_permit_has_expired,
    test_results.test_a_failed_command_is_a_verified_result_too,
    test_results.test_the_domain_rejects_the_result,
    test_results.test_a_verified_outcome_that_is_not_recorded,
    test_returns.test_a_return_after_the_input,
    test_settle.test_the_foundry_owner_does_not_replace_a_person,
    test_stops.test_a_stop_after_the_sign_out_waits_for_proof_or_expiry,
    test_stops.test_a_stop_meets_a_result,
]


def test_there_are_three_different_factories():
    assert len(FACTORIES) == 3
    for part in ("rings", "skill", "profiles", "executors", "machines", "workers", "limits"):
        assert len({str(factory[part]) for factory in FACTORIES.values()}) == 3, part


@scenario("Three kinds of factory")
@pytest.mark.parametrize("test", SAME, ids=[test.__name__ for test in SAME])
@pytest.mark.parametrize("name", FACTORIES)
def test_the_same_test_in_each_factory(server, name, test):
    made = []

    def world(plan=None, **more):
        made.append(World(server, FACTORIES[name] | (plan or {}), **more))
        return made[-1]

    try:
        test(world)
    finally:
        for one in made:
            one.close()


def test_the_service_names_nothing_of_a_factory():
    """No name from any settings stands in the code of the service."""
    from pathlib import Path

    import omnigate.service

    code = "\n".join(file.read_text() for file in Path(omnigate.service.__file__).parent.rglob("*.py"))
    for factory in FACTORIES.values():
        names = [*factory["rings"], *factory["profiles"], *factory["machines"], *factory["workers"], factory["skill"]]
        names += [program["name"] for rows in factory["executors"].values() for program in rows]
        for name in names:
            assert f'"{name}"' not in code, name

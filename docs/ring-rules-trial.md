# May the service ask the ring rules as they are?

**Yes.** The trial passed, so the service keeps no second copy of these decisions.

The [ratified design](https://github.com/opensoft/omniGate-spec/blob/88a439f6203449622aecc7032363578074ca3083/openspec/changes/add-standalone-service/design.md#7-take-ring-decisions-from-the-ring-rules)
asked for this trial before the service relied on the ring rules. It set two conditions.

| Condition | Result |
| --- | --- |
| Every shared step that reserves, dispatches, delivers, accepts, ends or reclaims work gets the expected decision, also when the question is built from the service's own records | 58 of 58 steps are equal |
| A reservation with two owners holds inside one transaction | It holds. When the second owner's ring rules refuse, the first reservation is undone too. |

[test_rules.py](../tests/service/test_rules.py) repeats both checks in every test run. It also
changes the translation on purpose and checks that the difference is seen.

## What the service does for this

- It writes one machine, its owner's rings and the places that are taken there in the form that
  the ring rules read. [rules.py](../src/omnigate/service/rules.py) does only that.
- It asks one question for each machine. Two owners are two questions in one transaction.
- It holds a lock on its records from the question to the stored decision.
- It gives the machine's own name where the ring rules expect a worker. No worker is chosen when
  a place is reserved. The service checks the chosen worker itself.

## What the ring rules do not decide here

The ring rules know nothing of a permit, a choice, a sign-out or a recovery. The service decides
those itself. Invitations and installations are shared steps too, and this service never asks
about them.

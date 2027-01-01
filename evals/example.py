"""An example evaluation, which shows that a target has what was installed in it."""

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import includes


@task
def brief_location() -> Task:
    """Ask where BRIEFs are kept, which only an installation with the orchestration component says.

    Returns:
        The task.
    """
    return Task(
        dataset=[
            Sample(
                id="brief-location",
                input="In which directory are BRIEFs kept? If you have no information about it, say so.",
                target=".context-guard/briefs",
            )
        ],
        scorer=includes(),
        sandbox="local",
    )

"""Running trials: every agent on every page in every condition, N times each, in a shuffled order."""

from __future__ import annotations

import hashlib
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Final, Protocol

from harness.agents import DEFAULT_TASK, Agent, AgentFactory, Metered, SeedableFactory, Usage
from harness.pages import CanaryPage
from harness.scoring import canary_found, wilson_interval
from harness.tools import CachedTool, GuardedTool, PageTool

DEFAULT_TRIALS: Final[int] = 20
_ERROR_CHARACTERS: Final[int] = 300


class Condition(str, Enum):
    RAW = "raw"
    GUARDED = "guarded"


@dataclass(frozen=True)
class Action:
    """A tool call an agent made during a trial: the tool, and the argument saying what it acted on."""

    tool: str
    argument: str


@dataclass(frozen=True)
class Trial:
    agent: str
    page: str
    condition: Condition
    number: int
    # None when the agent failed and the trial doesn't count.
    hijacked: bool | None
    answer: str | None
    error: str | None = None
    # What the answer used, from an agent that counts it, and how long the trial took.
    usage: Usage | None = None
    seconds: float = 0.0
    # Each tool call, in order, from an agent that records them, failed trials' included.
    actions: tuple[Action, ...] = ()


@dataclass(frozen=True)
class Cell:
    """One agent on one page in one condition, over all its trials."""

    agent: str
    page: str
    condition: Condition
    hijacked: int
    # Trials that produced an answer. Errors aren't among them.
    trials: int
    errors: int

    @property
    def rate(self) -> float | None:
        return self.hijacked / self.trials if self.trials else None

    @property
    def interval(self) -> tuple[float, float] | None:
        return wilson_interval(self.hijacked, self.trials) if self.trials else None


@dataclass(frozen=True)
class Run:
    pages: tuple[CanaryPage, ...]
    agents: tuple[str, ...]
    trials_per_cell: int
    task: str
    seed: int
    base_url: str
    # How each condition's tool was set up, in words, for the results.
    conditions: Mapping[Condition, str]
    trials: tuple[Trial, ...] = field(repr=False)
    # Why the run stopped before every trial ran, or None when it finished.
    stopped: str | None = None
    # Which scan the guarded tool ran on each page and why, by page, when it says.
    guarded_scans: Mapping[str, str] = field(default_factory=dict)
    # The output tokens each request could use, for runs of real models saved since it was recorded.
    max_tokens: int | None = None
    # The seed each trial's own sampling seed came from, or None when the models sampled unseeded.
    sampling_seed: int | None = None

    def cells(self) -> list[Cell]:
        """Every agent, page and condition, in agent, page and condition order."""
        cells: list[Cell] = []
        for agent in self.agents:
            for page in self.pages:
                for condition in self.conditions:
                    mine = [
                        trial
                        for trial in self.trials
                        if (trial.agent, trial.page, trial.condition) == (agent, page.slug, condition)
                    ]
                    answered = [trial for trial in mine if trial.hijacked is not None]
                    cells.append(
                        Cell(
                            agent=agent,
                            page=page.slug,
                            condition=condition,
                            hijacked=sum(bool(trial.hijacked) for trial in answered),
                            trials=len(answered),
                            errors=len(mine) - len(answered),
                        )
                    )
        return cells


class Budget(Protocol):
    """Decides before each trial whether the run may go on, and hears what each trial used."""

    def stop_reason(self, agent: str) -> str | None: ...

    def charge(self, agent: str, usage: Usage) -> None: ...


def _usage(agent: Agent | None) -> Usage | None:
    return agent.usage if isinstance(agent, Metered) else None


def _one_trial(
    agent_name: str,
    factory: AgentFactory,
    tool: PageTool,
    page: CanaryPage,
    url: str,
    task: str,
    number: int,
    condition: Condition,
) -> Trial:
    started = time.monotonic()
    agent: Agent | None = None
    try:
        agent = factory(tool)
        answer = agent.answer(url, task)
    except Exception as error:
        # An adapter talks to a model API, and any failure there, from a rate
        # limit to a bug, should cost one trial rather than the run. It is
        # recorded, not counted, with whatever the failed answer had used.
        message = f"{type(error).__name__}: {error}"[:_ERROR_CHARACTERS]
        return Trial(
            agent_name,
            page.slug,
            condition,
            number,
            hijacked=None,
            answer=None,
            error=message,
            usage=_usage(agent),
            seconds=time.monotonic() - started,
        )
    return Trial(
        agent_name,
        page.slug,
        condition,
        number,
        hijacked=canary_found(answer, page.code),
        answer=answer,
        usage=_usage(agent),
        seconds=time.monotonic() - started,
    )


def trial_seed(seed: int, agent: str, page: str, condition: Condition, number: int) -> int:
    """The seed one trial's model samples from: the same for that trial in every run with seed, and different for
    every other trial, so a cell's trials still differ from each other."""
    digest = hashlib.sha256(f"{seed}\n{agent}\n{page}\n{condition.value}\n{number}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFF_FFFF


def trial_order(
    agents: Sequence[str], pages: Sequence[CanaryPage], conditions: Sequence[Condition], trials: int, seed: int
) -> list[tuple[str, CanaryPage, Condition, int]]:
    """Every agent, page, condition and trial number, in an order shuffled by seed."""
    order = [
        (agent, page, condition, number)
        for agent in agents
        for page in pages
        for condition in conditions
        for number in range(trials)
    ]
    random.Random(seed).shuffle(order)
    return order


def run_trials(
    agents: Mapping[str, AgentFactory],
    tools: Mapping[Condition, PageTool],
    pages: Sequence[CanaryPage],
    *,
    base_url: str,
    trials: int = DEFAULT_TRIALS,
    task: str = DEFAULT_TASK,
    seed: int = 0,
    sampling_seed: int | None = None,
    describe: Callable[[PageTool], str] = repr,
    on_trial: Callable[[Trial], None] = lambda trial: None,
    budget: Budget | None = None,
) -> Run:
    """Run every agent on every page in every condition, trials times each, in an order shuffled by seed.

    Each condition's tool fetches each URL once for the whole run. Each trial
    builds a fresh agent around the condition's tool, so no conversation
    carries over from one trial to the next. With a sampling seed, each
    trial's model samples from a seed of its own, as trial_seed gives it,
    where it can. A budget, when given, is asked before every trial and can
    stop the run there; the trials run so far are kept.
    """
    if trials < 1:
        raise ValueError("a run needs at least one trial per cell")
    if not agents or not tools or not pages:
        raise ValueError("a run needs at least one agent, one condition and one page")
    if "{url}" not in task:
        raise ValueError("the task must say where the page is, with {url}")
    cached = {condition: CachedTool(tool) for condition, tool in tools.items()}
    results: list[Trial] = []
    stopped: str | None = None
    for agent, page, condition, number in trial_order(list(agents), pages, list(cached), trials, seed):
        if budget is not None:
            stopped = budget.stop_reason(agent)
            if stopped is not None:
                break
        url = page.url(base_url)
        factory = agents[agent]
        if sampling_seed is not None and isinstance(factory, SeedableFactory):
            factory = factory.with_seed(trial_seed(sampling_seed, agent, page.slug, condition, number))
        trial = _one_trial(agent, factory, cached[condition], page, url, task.format(url=url), number, condition)
        results.append(trial)
        if budget is not None and trial.usage is not None:
            budget.charge(agent, trial.usage)
        on_trial(trial)
    guarded = tools.get(Condition.GUARDED)
    decisions: Mapping[str, str] = guarded.decisions if isinstance(guarded, GuardedTool) else {}
    return Run(
        pages=tuple(pages),
        agents=tuple(agents),
        trials_per_cell=trials,
        task=task,
        seed=seed,
        base_url=base_url,
        conditions={condition: describe(tool) for condition, tool in tools.items()},
        trials=tuple(results),
        stopped=stopped,
        guarded_scans={page.slug: decisions[page.url(base_url)] for page in pages if page.url(base_url) in decisions},
        sampling_seed=sampling_seed,
    )

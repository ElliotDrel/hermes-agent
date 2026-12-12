"""JSON scenario contract shared by the miner and runner."""

from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from typing import Literal

FOOD = "mcp__carb_manager__log_food"
WRITES = {FOOD, "mcp__carb_manager__edit_entry", "mcp__carb_manager__delete_entry",
          "mcp__whoop_journal__whoop_log_journal"}
Before = Literal["compress", "restart", "continue"]
PHOTOS = Path(__file__).parent / "photos"


@dataclass(frozen=True)
class Write:
    tool: str
    args: dict

    def __post_init__(self):
        if self.tool not in {name.split("__")[-1] for name in WRITES} or not isinstance(self.args, dict):
            raise ValueError("Expected a ledger tool and an argument subset")


@dataclass(frozen=True)
class Step:
    text: str
    expected: tuple[Write, ...]
    photos: tuple[str, ...] = ()
    before: Before = "continue"
    queued: bool = False

    def __post_init__(self):
        if not isinstance(self.text, str) or not isinstance(self.queued, bool):
            raise ValueError("Expected message text and a boolean queue flag")
        if self.before not in {"compress", "restart", "continue"}:
            raise ValueError("Unknown scenario action")
        if any(Path(name).name != name or Path(name).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}
               for name in self.photos):
            raise ValueError("Use photo filenames only")


@dataclass(frozen=True)
class Case:
    kinds: tuple[str, ...]
    steps: tuple[Step, ...]

    @classmethod
    def parse(cls, obj):
        if set(obj) != {"steps", "kinds"} or any(
            set(step) - {"text", "expected", "photos", "before", "queued"} for step in obj["steps"]
        ):
            raise ValueError("Unknown scenario or step fields")
        steps = tuple(
            Step(text=step["text"], expected=tuple(Write(**w) for w in step["expected"]),
                 photos=tuple(step.get("photos", ())), before=step.get("before", "continue"),
                 queued=step.get("queued", False))
            for step in obj["steps"]
        )
        if not steps or steps[-1].queued:
            raise ValueError("A scenario must end with a reply checkpoint")
        if not any(step.expected for step in steps) or any(not w.args for step in steps for w in step.expected):
            raise ValueError("Review each case and supply nonempty expected write arguments")
        if any(a.queued and b.before != "continue" for a, b in pairwise(steps)):
            raise ValueError("Finish a queued burst before compression or restart")
        return cls(tuple(obj["kinds"]), steps)

    def json(self):
        return asdict(self)


def standard() -> Case:
    """PR #14's two turns, photo, /compress, restart, then three busy inputs."""
    actions: dict[int, Before] = {2: "compress", 3: "restart"}
    steps = []
    for index in range(6):
        label = f"Item {index + 1}"
        args = {"name": label, "serving_grams": 40}
        steps.append(Step(
            f'Log 40 g once as "{label}" for lunch today. Use serving_grams and this exact name.',
            (Write("log_food", args),), {1: ("01.jpg",), 4: ("02.jpg",)}.get(index, ()),
            actions.get(index, "continue"), queued=index in {3, 4},
        ))
    return Case(("continuity",), tuple(steps))

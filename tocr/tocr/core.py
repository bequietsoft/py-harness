"""Core: schema, metric and crossover math. Pure data, zero execution."""
from dataclasses import dataclass, field

COMPLEXITY = {
    "constant":  lambda n: 1.0,
    "linear":    lambda n: float(n),
    "quadratic": lambda n: float(n) * float(n),
}
RESULT_TYPES = ("process", "file", "text")


@dataclass
class Card:
    """One element of S(R): objects O + connection C + its mass."""
    id: str
    objects: list = field(default_factory=list)
    connection: list = field(default_factory=list)
    mass: dict = field(default_factory=dict)
    complexity: str = "constant"
    exec: list = field(default_factory=list)  # optional shell steps (adapter-level)

    def validate(self):
        if not self.id or not isinstance(self.id, str):
            raise ValueError("card.id must be a non-empty string")
        if self.complexity not in COMPLEXITY:
            raise ValueError(f"card {self.id}: complexity must be one of {list(COMPLEXITY)}")
        for k, v in self.mass.items():
            if not isinstance(v, (int, float)) or v < 0:
                raise ValueError(f"card {self.id}: mass[{k!r}] must be a non-negative number")
        for step in self.connection:
            if not isinstance(step, str) or not step.strip():
                raise ValueError(f"card {self.id}: connection entries must be strings 'a -> b'")


@dataclass
class TocrSpec:
    """A TOCR card: fixed R + the enumerable space S(R) + normalization weights."""
    id: str
    result: dict                 # machine-checkable postcondition of R
    cards: list = field(default_factory=list)
    weights: dict = field(default_factory=dict)

    def validate(self):
        if not self.id:
            raise ValueError("spec.id is required")
        r = self.result
        if not isinstance(r, dict) or r.get("type") not in RESULT_TYPES:
            raise ValueError(f"spec.result.type must be one of {RESULT_TYPES}")
        if r["type"] == "process":
            if not r.get("cmd"):
                raise ValueError("process result requires 'cmd'")
            if not isinstance(r.get("expect", {}), dict):
                raise ValueError("process result 'expect' must be a dict")
        for c in self.cards:
            c.validate()


def mass_in_currency(mass: dict, weights: dict) -> float:
    """Normalize heterogeneous mass (hours, tokens, money, cpu) into one unit."""
    return float(sum(float(mass.get(k, 0)) * float(weights.get(k, 0)) for k in mass))


def energy(m: float, complexity: str, n: float) -> float:
    """E = M * f(n)^2 with individual complexity per card."""
    f = COMPLEXITY[complexity](n)
    return m * f * f


def crossover(m1: float, c1: str, m2: float, c2: str, lo: float = 1.0, hi: float = 1e12) -> float | None:
    """Smallest n where card2 overtakes card1 (E2 < E1). None if it never does.

    E1 = m1*f1(n)^2, E2 = m2*f2(n)^2. For equal complexities crossover is
    degenerate (pure mass comparison); we only report meaningful crossings.
    """
    for n in _linspace(lo, hi, 240):
        e1, e2 = energy(m1, c1, n), energy(m2, c2, n)
        if e2 < e1 and energy(m2, c2, lo) >= energy(m1, c1, lo):
            return n
    return None


def _linspace(lo: float, hi: float, steps: int):
    for i in range(steps):
        yield lo * (hi / lo) ** (i / (steps - 1)) if steps > 1 else lo

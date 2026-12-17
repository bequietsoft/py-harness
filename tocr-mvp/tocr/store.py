"""Load TOCR cards from YAML files. No DB in MVP."""
import yaml
from .core import Card, TocrSpec


def load_spec(path: str) -> TocrSpec:
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not isinstance(raw, dict) or "tocr" not in raw:
        raise ValueError(f"{path}: expected top-level key 'tocr'")
    body = raw["tocr"]
    cards = [Card(**c) for c in body.get("cards", [])]
    spec = TocrSpec(
        id=body.get("id", ""),
        result=body.get("result", {}),
        cards=cards,
        weights=body.get("weights", {}),
    )
    spec.validate()
    return spec


def save_spec(spec: TocrSpec, path: str) -> None:
    data = {"tocr": {
        "id": spec.id,
        "result": spec.result,
        "weights": spec.weights,
        "cards": [
            {"id": c.id, "objects": c.objects, "connection": c.connection,
             "mass": c.mass, "complexity": c.complexity, "exec": c.exec}
            for c in spec.cards
        ],
    }}
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False)

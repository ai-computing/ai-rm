"""Local commands. JSONL inputs and JSON model files only."""
import argparse
import json
from pathlib import Path

from .model import evaluate, shadow, train, validate


def rows(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def save(path, model):
    validate(model)
    with path.open("x", encoding="utf-8") as f:
        json.dump(model, f, indent=2, allow_nan=False)
        f.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("train", "evaluate", "shadow"))
    parser.add_argument("trace", type=Path)
    parser.add_argument("model", type=Path)
    args = parser.parse_args(argv)
    try:
        data = rows(args.trace)
        if args.command == "train":
            save(args.model, train(data))
            return
        model = json.loads(args.model.read_text(encoding="utf-8"))
        validate(model)
        if args.command == "evaluate":
            print(json.dumps(evaluate(model, data), indent=2))
        else:
            for row in data:
                print(json.dumps(shadow(model, row)))
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

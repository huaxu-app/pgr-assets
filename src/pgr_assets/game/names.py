import os
from collections.abc import Callable, Generator
from contextlib import contextmanager


class NameList:
    def __init__(self, home: str):
        self._path = os.path.join(home, "names")

    def read(self) -> set[str]:
        try:
            with open(self._path, encoding="utf-8", errors="replace") as handle:
                return {line for line in handle.read().split("\n") if line}
        except FileNotFoundError:
            return set()

    @contextmanager
    def append(self) -> Generator[Callable[[str], None]]:
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        with open(self._path, "a", encoding="utf-8", newline="\n") as handle:
            # ends a torn line
            handle.write("\n")

            def add(name: str) -> None:
                # survives a crash
                handle.write(f"{name}\n")
                handle.flush()

            yield add

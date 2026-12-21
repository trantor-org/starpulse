# The Rust extension's interface (starpulse/views/tile/src/lib.rs), for the type checker: the module ships compiled.

def tile(parent: list[tuple[float, float]], weights: list[float]) -> list[list[tuple[float, float]]]:
    """The convex `parent` cut into one convex cell per weight, each of an area near its share of the parent's."""

"""Grade a native shader-catalog run.

The declared unsupported set is an upper bound, not a required failure set: a
host where those shaders compile is a valid host, and only a failure outside the
declared set fails the gate. This module holds no Blender import, so the unit
suite can feed both host outcomes to the same grading logic the harness uses.
"""

DECLARED_UNSUPPORTED = frozenset({
    "synth/scope/scope.createinfo.json",
    "synth/spectrum/spectrum.createinfo.json",
})

QUALIFIED = "qualified_with_known_unsupported"


def grade(result, declared=DECLARED_UNSUPPORTED):
    """Return the catalog status, or raise AssertionError when the run is not qualified."""
    expected = result["expected"]
    executed = result["executed"]
    if len(executed) != expected:
        raise AssertionError("%d of %d packaged shaders executed" % (len(executed), expected))
    undeclared = sorted({entry["shader"] for entry in result["unexpected_failures"]})
    if undeclared:
        raise AssertionError("%d shader compile failures outside the declared set: %s"
                             % (len(undeclared), ", ".join(undeclared)))
    failing = {entry["shader"] for entry in result["known_unsupported"]}
    outside = sorted(failing - set(declared))
    if outside:
        raise AssertionError("declared-unsupported entries that are not declared: %s"
                             % ", ".join(outside))
    return QUALIFIED

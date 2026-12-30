"""Grade the native harness results without importing Blender."""


def grade_catalog(result, declared_unsupported=()):
    """Every program must compile or have an explicitly permitted failure."""
    failures = result["unexpected_failures"]
    result["known_unsupported"] = [f for f in failures if f["shader"] in declared_unsupported]
    unexpected = [f for f in failures if f["shader"] not in declared_unsupported]
    result["unexpected_failures"] = unexpected
    if result["expected"] != 403:
        raise AssertionError("packaged shader denominator changed")
    executed = set(result["executed"])
    if len(executed) != result["expected"] or len(result["executed"]) != result["expected"]:
        raise AssertionError("incomplete shader catalog execution")
    if unexpected:
        raise AssertionError("%d unexpected shader compile failures" % len(unexpected))
    if set(result["compiled"]) | {f["shader"] for f in failures} != executed:
        raise AssertionError("missing shader compile result")
    # A program that compiled at least one variant is not unsupported: excusing
    # its failed variant would hide the regression behind the permission.
    excused = {f["shader"] for f in failures if f["shader"] in declared_unsupported}
    both = sorted(excused & set(result["compiled"]))
    if both:
        raise AssertionError("%d shader programs both compiled and declared unsupported: %s"
                             % (len(both), ", ".join(both)))
    result["status"] = "qualified"

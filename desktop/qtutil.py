"""Small shared Qt helpers."""


def delete_later(process):
    """deleteLater() on a wrapper whose C++ object teardown already destroyed
    raises RuntimeError — at shutdown ordering is not ours to control."""
    try:
        process.deleteLater()
    except RuntimeError:
        pass



def _safe_emit(signal, *args):
    try:
        signal.emit(*args)
    except RuntimeError:
        pass

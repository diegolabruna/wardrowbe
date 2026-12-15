"""What RembgProvider's child process runs.

The child imports this module by name, so it stays light: importing anything under app.services
would load that package's __init__ (SQLAlchemy models, the AI client...) into the child for
nothing. rembg is imported here and only here: it is an optional extra (requirements-extras.txt),
and importing it in the worker itself would pin its libraries in the worker's memory for good.
"""

from PIL import Image

_session = None


def load_session(model: str) -> None:
    global _session
    from rembg import new_session

    _session = new_session(model)


def remove(image: Image.Image) -> Image.Image:
    from rembg import remove as rembg_remove

    return rembg_remove(image, session=_session)

"""Output destinations chosen by the client: only under the folders listed in OUTPUT_DIRS.

This checks the parameter given to the algorithm; it does not confine what a script writes.
"""

from __future__ import annotations

from pathlib import Path

from .config import Settings

# Values meaning "no destination": the server then writes in the folder of the job.
UNSET = (None, "", "TEMPORARY_OUTPUT")


def check_destination(value: object, settings: Settings) -> str:
    """The resolved path, or ValueError with a message for the client."""
    if not isinstance(value, str) or "|" in value or not Path(value).is_absolute():
        raise ValueError("un chemin absolu du serveur est attendu")
    if not settings.output_dirs:
        raise ValueError("le serveur n'autorise aucun dossier de destination (OUTPUT_DIRS)")
    path = Path(value).resolve()  # follows `..` and links before any comparison
    allowed = [Path(d).resolve() for d in settings.output_dirs]
    # Never inside the folders of the service: jobs of others, state, published algorithms.
    reserved = [d.resolve() for d in (settings.results_dir, settings.state_dir, settings.algorithms_dir)]
    if not any(path.is_relative_to(d) for d in allowed) or any(path.is_relative_to(d) for d in reserved):
        raise ValueError(f"hors des dossiers autorisés ({', '.join(settings.output_dirs)})")
    if not path.parent.is_dir():
        raise ValueError(f"le dossier {path.parent} n'existe pas sur le serveur")
    return str(path)

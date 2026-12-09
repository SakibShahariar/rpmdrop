# Contributing

Thanks for helping with RpmDrop.

## Development principles

- Keep the first release focused on installing local RPM files.
- Prefer GTK 4 and libadwaita patterns over custom widgets.
- Keep package inspection separate from package installation.
- Never run the GUI as root or invoke privileged commands through a shell.
- Show users what a transaction will change before asking them to authorize it. The optional Files **Install RPM…** action is the documented exception: it uses an in-Files confirmation dialog stating that no preview is shown, then installs with `pkexec dnf`; it never installs silently.
- Treat unknown signature trust as unknown, not as success.

## Checks

Install the development extras and run:

```sh
python -m pip install -e '.[dev]'
pytest
ruff check --no-cache .
```

GUI development additionally requires system GTK 4, libadwaita, and PyGObject packages.

`tests/gtk_smoke.py`, `tests/nautilus_smoke.py`, and `tests/dnf5_integration.py` are CI-only scripts that need Xvfb, a session bus, or a live DNF5 daemon. They are intentionally not collected by plain `pytest`; the Fedora workflow runs them explicitly.

Keep commits focused and use clear conventional commit messages. Include an issue number when a commit resolves a tracked issue.

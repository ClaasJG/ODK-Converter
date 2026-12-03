# odk-converter

Connects to an ODK Central project, turns each new submission into Word and Excel documents
from templates, saves them and then deletes the submission from Central.

How to write templates is explained (in German) in [TEMPLATES.md](TEMPLATES.md).
A small demo form is in [examples/forms/](examples/forms/), its templates in
[examples/templates/](examples/templates/).

## Development

```sh
poetry install
poetry run pytest
poetry run odk-converter --help
```

## Configuration

Set via environment variables (or the matching options, see `--help`):

## Container

```sh
podman build -t odk-converter .
podman run --rm \
  -e ODK_CENTRAL_URL=https://central.example.org \
  -e ODK_CENTRAL_USER=converter@example.org \
  -e ODK_CENTRAL_PASSWORD_FILE=/run/secrets/odk_password \
  -e ODK_PROJECT="My project" \
  -e TZ=Europe/Berlin \
  -v ./templates:/templates:ro,Z \
  -v ./output:/output:Z \
  odk-converter
```

The container runs as uid 10001, so `/output` must be writable for it.

## Please
- Run only one instance per project.

## Running with ODK Central

See [examples/README.md](examples/README.md) for a compose setup that starts Central and the converter together.

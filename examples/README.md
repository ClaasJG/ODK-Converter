# Running with ODK Central

[compose.yml](compose.yml) starts Central and the converter together.
Central has no ready-made images, so it is built from its repository:

```sh
cd examples   # you are here
git clone --recursive https://github.com/getodk/central
cp central/.env.template central/.env      # set DOMAIN, SYSADMIN_EMAIL, SSL_TYPE
touch central/files/allow-postgres14-upgrade   # required by Central for new installs
echo 'choose-a-password' > password.txt
mkdir -p output && chmod a+w output

export COMPOSE_FILE=central/docker-compose.yml:compose.yml
docker compose up -d
docker compose exec -T service sh -c \
  'odk-cmd --email "$SYSADMIN_EMAIL" user-create && odk-cmd --email "$SYSADMIN_EMAIL" user-promote' < password.txt
```

Then create the project `Test` in Central and upload
[forms/demo_inspektion.xlsx](forms/demo_inspektion.xlsx); its templates are already in
[templates/](templates/). The converter logs in as `SYSADMIN_EMAIL` and talks to Central inside the
compose network, so it needs neither TLS nor the domain.

## Domain and TLS

Both are configured in `central/.env` and only concern Central's web interface.
See: [getodk - custom-ssl-certificate](https://docs.getodk.org/central-install-digital-ocean/#using-a-custom-ssl-certificate)

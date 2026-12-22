# Licences

Prashikshan OS itself is licensed under the Apache License 2.0 (`../LICENSE`). Credits are in `../NOTICE`.

The offline install package (`scripts/airgap-package.sh`) copies this folder, with `LICENSE` and `NOTICE` added to it, into the package as `LICENSES/`, so the texts travel with the images.

| Component | Where it is used | Licence | Text | Source |
|---|---|---|---|---|
| three.js r170 | bundled: `app/static/vendor/three/` (sign-in page scene) | MIT | `MIT-three.js.txt` | https://github.com/mrdoob/three.js (tag r170) |
| PostgreSQL 16 | `db` image `postgres:16.16-alpine` | PostgreSQL License | inside the image | https://www.postgresql.org/ftp/source/ |
| Caddy 2 | `proxy` image `caddy:2.11.9-alpine` | Apache 2.0 | `../LICENSE` (same text) | https://github.com/caddyserver/caddy |
| Python and the packages in `app/requirements.txt` | `app` image | PSF License and each package's own | inside the image | https://www.python.org, https://pypi.org |
| Keycloak (Full edition) | `quay.io/keycloak/keycloak:26.8.2` | Apache 2.0 | `../LICENSE` (same text) | https://github.com/keycloak/keycloak |
| Mattermost Team Edition (Full edition) | `mattermost/mattermost-team-edition:10.11.26` | MIT-licensed binaries | inside the image | https://github.com/mattermost/mattermost |
| Vaultwarden (Full edition) | `vaultwarden/server:1.37.5-alpine` | GNU AGPL v3.0 | `AGPL-3.0.txt` | https://github.com/dani-garcia/vaultwarden (tag 1.37.5) |
| Samba (test directory only, Full edition) | `identity/mock-ad` image | GNU GPL v3.0 | `GPL-3.0.txt` | https://www.samba.org/samba/download/ |

All of these run unmodified, each in its own container. The source of each GPL or AGPL component is available from the upstream project at the version named above.
